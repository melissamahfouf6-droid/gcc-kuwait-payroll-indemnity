# Part of GCC Payroll Indemnity. LGPL-3.0.

from markupsafe import Markup, escape

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.float_utils import float_compare, float_is_zero, float_round

from odoo.addons.gcc_payroll_indemnity.services.indemnity_calculator import (
    FULL_ENTITLEMENT_SEPARATIONS,
    IndemnityError,
    IndemnityInput,
    SEPARATION_TERMINATION,
    compute_indemnity,
)

KIND_MONTHLY = 'monthly'
KIND_SETTLEMENT = 'settlement'


class GccIndemnityAccrual(models.Model):
    _name = 'gcc.indemnity.accrual'
    _description = 'End-of-Service Indemnity Run'
    _inherit = ['mail.thread']
    _order = 'period_end desc, id desc'

    name = fields.Char(required=True, default='New', copy=False, readonly=True)
    employee_id = fields.Many2one('hr.employee', required=True, index=True, check_company=True, readonly=True)
    version_id = fields.Many2one('hr.version', readonly=True, check_company=True)
    company_id = fields.Many2one('res.company', required=True, index=True, default=lambda self: self.env.company, readonly=True)
    policy_id = fields.Many2one('gcc.indemnity.policy', readonly=True, check_company=True)
    currency_id = fields.Many2one('res.currency', required=True, readonly=True, string='Salary Currency')
    kind = fields.Selection(
        [(KIND_MONTHLY, 'Monthly accrual'), (KIND_SETTLEMENT, 'Final settlement')],
        required=True,
        readonly=True,
        index=True,
    )
    separation_type = fields.Selection(
        [
            ('termination', 'Employer termination'),
            ('end_of_contract', 'End of fixed term'),
            ('resignation', 'Resignation'),
            ('dismissal_for_cause', 'Dismissal for cause'),
        ],
        required=True,
        readonly=True,
    )
    period_start = fields.Date(required=True, readonly=True, index=True)
    period_end = fields.Date(required=True, readonly=True, index=True)
    state = fields.Selection(
        [('draft', 'Draft'), ('posted', 'Posted'), ('cancelled', 'Cancelled')],
        required=True,
        default='draft',
        tracking=True,
        index=True,
        readonly=True,
    )
    service_days = fields.Integer(readonly=True)
    completed_years = fields.Integer(readonly=True)
    extra_days = fields.Integer(readonly=True)
    monthly_remuneration = fields.Monetary(readonly=True, currency_field='currency_id')
    gross_amount = fields.Monetary(string='Gross indemnity', readonly=True, currency_field='currency_id')
    cap_applied = fields.Boolean(readonly=True)
    factor_numerator = fields.Integer(readonly=True)
    factor_denominator = fields.Integer(readonly=True)
    entitled_amount = fields.Monetary(
        string='Statutory entitlement',
        readonly=True,
        currency_field='currency_id',
        help='Article 51 amount after the cap and, for a settlement, the Article 53 factor.',
    )
    book_provision = fields.Monetary(
        string='Provision already booked',
        readonly=True,
        currency_field='currency_id',
    )
    expense_amount = fields.Monetary(
        string='Profit and loss movement',
        readonly=True,
        currency_field='currency_id',
        help='Positive amounts debit indemnity expense. Negative amounts release the provision.',
    )
    payout_amount = fields.Monetary(readonly=True, currency_field='currency_id')
    calculation_breakdown = fields.Text(readonly=True)
    move_id = fields.Many2one(
        'account.move',
        string='Journal Entry',
        readonly=True,
        copy=False,
        groups='account.group_account_invoice',
    )
    reversal_move_id = fields.Many2one(
        'account.move',
        string='Reversal Entry',
        readonly=True,
        copy=False,
        groups='account.group_account_invoice',
    )

    _gcc_period_order = models.Constraint(
        'CHECK(period_start <= period_end)',
        'The accrual period start must be on or before the period end.',
    )
    _gcc_unique_monthly_period = models.UniqueIndex(
        "(employee_id, period_start, period_end) WHERE kind = 'monthly' AND state <> 'cancelled'",
        'An indemnity accrual already exists for this employee and period.',
    )
    _gcc_unique_settlement = models.UniqueIndex(
        "(employee_id) WHERE kind = 'settlement' AND state <> 'cancelled'",
        'A final indemnity settlement already exists for this employee.',
    )

    @api.model
    def _gcc_check_manager(self):
        if self.env.su:
            return
        if not self.env.user.has_group('hr.group_hr_manager'):
            raise AccessError(self.env._(
                'Only an HR Manager can post, cancel, or generate indemnity runs and WPS files.'
            ))

    @api.model_create_multi
    def create(self, vals_list):
        sequence = self.env['ir.sequence']
        prepared = []
        for vals in vals_list:
            vals = dict(vals)
            if not vals.get('name') or vals['name'] == 'New':
                vals['name'] = sequence.next_by_code('gcc.indemnity.accrual') or 'New'
            prepared.append(vals)
        self._gcc_precheck_vals(prepared)
        return super().create(prepared)

    def write(self, vals):
        self.check_access('write')
        protected = set(vals) - {'state', 'move_id', 'reversal_move_id'}
        if protected and any(record.state == 'posted' for record in self):
            raise UserError(self.env._('Posted indemnity runs cannot be edited. Cancel the run to reverse it.'))
        return super().write(vals)

    def unlink(self):
        self.check_access('unlink')
        if any(record.state != 'draft' for record in self):
            raise UserError(self.env._(
                'Posted and cancelled indemnity runs stay in the audit trail. Cancel a posted run to reverse its journal entry.'
            ))
        return super().unlink()

    def copy(self, default=None):
        raise UserError(self.env._('Indemnity runs are created by the accrual and settlement wizards.'))

    @api.constrains('employee_id', 'period_start', 'period_end', 'kind', 'state')
    def _check_no_duplicate_period(self):
        for record in self.filtered(lambda run: run.state != 'cancelled'):
            if record.period_start > record.period_end:
                raise ValidationError(self.env._(
                    'The accrual period start must be on or before the period end.'
                ))
            if record.kind == KIND_MONTHLY:
                overlap = self.sudo().search([
                    ('id', '!=', record.id),
                    ('employee_id', '=', record.employee_id.id),
                    ('kind', '=', KIND_MONTHLY),
                    ('state', '!=', 'cancelled'),
                    ('period_start', '<=', record.period_end),
                    ('period_end', '>=', record.period_start),
                ], limit=1)
                if overlap:
                    raise ValidationError(self.env._(
                        '%(employee)s already has indemnity run %(run)s covering %(start)s to %(end)s.',
                        employee=record.employee_id.name,
                        run=overlap.name,
                        start=overlap.period_start,
                        end=overlap.period_end,
                    ))
            else:
                other = self.sudo().search([
                    ('id', '!=', record.id),
                    ('employee_id', '=', record.employee_id.id),
                    ('kind', '=', KIND_SETTLEMENT),
                    ('state', '!=', 'cancelled'),
                ], limit=1)
                if other:
                    raise ValidationError(self.env._(
                        '%(employee)s already has a final settlement (%(run)s).',
                        employee=record.employee_id.name,
                        run=other.name,
                    ))

    @api.model
    def _gcc_precheck_vals(self, vals_list):
        monthly_seen = []
        settlement_seen = set()
        for vals in vals_list:
            if vals.get('state') == 'cancelled':
                continue
            kind = vals.get('kind')
            employee_id = vals.get('employee_id')
            period_start = fields.Date.to_date(vals.get('period_start')) if vals.get('period_start') else False
            period_end = fields.Date.to_date(vals.get('period_end')) if vals.get('period_end') else False
            if period_start and period_end and period_start > period_end:
                raise ValidationError(self.env._(
                    'The accrual period start must be on or before the period end.'
                ))
            employee = self.env['hr.employee'].browse(employee_id)
            if kind == KIND_MONTHLY:
                for seen_employee, seen_start, seen_end in monthly_seen:
                    if seen_employee == employee_id and seen_start <= period_end and seen_end >= period_start:
                        raise ValidationError(self.env._(
                            'This batch accrues %(employee)s twice for overlapping periods.',
                            employee=employee.name,
                        ))
                monthly_seen.append((employee_id, period_start, period_end))
                overlap = self.sudo().search([
                    ('employee_id', '=', employee_id),
                    ('kind', '=', KIND_MONTHLY),
                    ('state', '!=', 'cancelled'),
                    ('period_start', '<=', period_end),
                    ('period_end', '>=', period_start),
                ], limit=1)
                if overlap:
                    raise ValidationError(self.env._(
                        '%(employee)s already has indemnity run %(run)s covering %(start)s to %(end)s.',
                        employee=employee.name,
                        run=overlap.name,
                        start=overlap.period_start,
                        end=overlap.period_end,
                    ))
            elif kind == KIND_SETTLEMENT:
                if employee_id in settlement_seen:
                    raise ValidationError(self.env._(
                        'This batch settles %(employee)s more than once.',
                        employee=employee.name,
                    ))
                settlement_seen.add(employee_id)
                other = self.sudo().search([
                    ('employee_id', '=', employee_id),
                    ('kind', '=', KIND_SETTLEMENT),
                    ('state', '!=', 'cancelled'),
                ], limit=1)
                if other:
                    raise ValidationError(self.env._(
                        '%(employee)s already has a final settlement (%(run)s).',
                        employee=employee.name,
                        run=other.name,
                    ))

    @api.model
    def accrue_month(self, employee, period_start, period_end):
        """Book the movement in the employer-termination liability for one period."""
        self._gcc_check_manager()
        employee.ensure_one()
        period_start = fields.Date.to_date(period_start)
        period_end = fields.Date.to_date(period_end)
        self._reject_posted_settlement(employee)
        version = self._ready_version(employee, period_end)
        if version.contract_date_end and version.contract_date_end < period_start:
            raise UserError(self.env._(
                '%(employee)s left on %(left)s, which is before this accrual period.',
                employee=employee.name,
                left=version.contract_date_end,
            ))
        liability = self._liability(version, period_end, SEPARATION_TERMINATION)
        digits = version._gcc_precision_digits()
        prior = self._booked_provision(employee, version.gcc_salary_currency_id, digits)
        movement = float_round(liability.entitled_amount - prior, precision_digits=digits)
        note = self._movement_note(
            kind_label='Monthly provision',
            assumption='Employer termination. The balance sheet carries the full Article 51 liability, not the resignation reduction.',
            result=liability,
            prior=prior,
            movement=movement,
            payout=0.0,
            digits=digits,
            currency_name=version.gcc_salary_currency_id.name,
        )
        accrual = self.create(self._snapshot_vals(
            employee, version, KIND_MONTHLY, SEPARATION_TERMINATION,
            period_start, period_end, liability, prior, movement, 0.0, note,
        ))
        accrual.action_post()
        return accrual

    @api.model
    def settle(self, employee, departure_date, separation):
        """Clear the provision and recognise the amount actually payable."""
        self._gcc_check_manager()
        employee.ensure_one()
        departure_date = fields.Date.to_date(departure_date)
        if separation not in dict(self._fields['separation_type'].selection):
            raise UserError(self.env._('Unknown separation type.'))
        self._reject_posted_settlement(employee)
        version = self._ready_version(employee, departure_date)
        later = self.sudo().search([
            ('employee_id', '=', employee.id),
            ('kind', '=', KIND_MONTHLY),
            ('state', '=', 'posted'),
            ('period_end', '>', departure_date),
        ], limit=1)
        if later:
            raise UserError(self.env._(
                'Monthly run %(run)s ends on %(end)s, after the departure date %(departure)s. '
                'Cancel that run and accrue only through the last day worked before settling.',
                run=later.name,
                end=later.period_end,
                departure=departure_date,
            ))
        liability = self._liability(version, departure_date, separation)
        digits = version._gcc_precision_digits()
        prior = self._booked_provision(employee, version.gcc_salary_currency_id, digits)
        payout = liability.entitled_amount
        movement = float_round(payout - prior, precision_digits=digits)
        assumption = (
            'Full Article 51 entitlement.'
            if separation in FULL_ENTITLEMENT_SEPARATIONS
            else 'Article 53 resignation scale.'
            if separation == 'resignation'
            else 'Dismissal for cause pays no indemnity and releases the provision.'
        )
        note = self._movement_note(
            kind_label='Final settlement',
            assumption=assumption,
            result=liability,
            prior=prior,
            movement=movement,
            payout=payout,
            digits=digits,
            currency_name=version.gcc_salary_currency_id.name,
        )
        accrual = self.create(self._snapshot_vals(
            employee, version, KIND_SETTLEMENT, separation,
            departure_date, departure_date, liability, prior, movement, payout, note,
        ))
        accrual.action_post()
        return accrual

    def action_post(self):
        self._gcc_check_manager()
        for accrual in self:
            if accrual.state != 'draft':
                raise UserError(self.env._('Only draft indemnity runs can be posted.'))
            accrual._post_journal()
        return True

    def action_cancel(self):
        self._gcc_check_manager()
        for accrual in self.sorted(lambda run: (run.period_end, run.id), reverse=True):
            accrual._cancel_one()
        return True

    def action_open_move(self):
        self.ensure_one()
        self._gcc_check_manager()
        if not self.env.user.has_group('account.group_account_invoice'):
            raise AccessError(self.env._('Accounting access is required to open the indemnity journal entry.'))
        move = self.sudo().move_id
        if not move:
            raise UserError(self.env._('This run did not create a journal entry.'))
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('Indemnity Journal Entry'),
            'res_model': 'account.move',
            'res_id': move.id,
            'view_mode': 'form',
            'target': 'current',
        }

    @api.model
    def _reject_posted_settlement(self, employee):
        settlement = self.sudo().search([
            ('employee_id', '=', employee.id),
            ('kind', '=', KIND_SETTLEMENT),
            ('state', '=', 'posted'),
        ], limit=1)
        if settlement:
            raise ValidationError(self.env._(
                '%(employee)s was settled on %(run)s. Cancel that settlement before posting another indemnity run.',
                employee=employee.name,
                run=settlement.name,
            ))

    @api.model
    def _ready_version(self, employee, as_of):
        version = employee._gcc_version_on(as_of)
        if not version:
            raise UserError(self.env._('%s has no contract version.', employee.name))
        if not version.gcc_indemnity_eligible:
            raise UserError(self.env._('%s is not eligible for end-of-service indemnity.', employee.name))
        if not version.gcc_accrual_start_date:
            raise UserError(self.env._('Set the indemnity accrual start date on %s.', employee.name))
        if as_of < version.gcc_accrual_start_date:
            raise UserError(self.env._(
                'The run date %(as_of)s is before the accrual start %(start)s for %(employee)s.',
                as_of=as_of,
                start=version.gcc_accrual_start_date,
                employee=employee.name,
            ))
        if not version.gcc_salary_currency_id:
            raise UserError(self.env._('Set the salary currency on %s.', employee.name))
        return version

    @api.model
    def _liability(self, version, as_of, separation):
        policy = version.company_id._gcc_active_indemnity_policy()
        try:
            return compute_indemnity(IndemnityInput(
                accrual_start=version.gcc_accrual_start_date,
                as_of=as_of,
                monthly_remuneration=version.gcc_monthly_remuneration,
                precision_digits=version._gcc_precision_digits(),
                day_basis=policy.day_basis,
                cap_months=policy.cap_months,
                tiers=policy._tier_specs(),
                separation=separation,
                bands=policy._band_specs(),
                currency_name=version.gcc_salary_currency_id.name or '',
            ))
        except IndemnityError as error:
            raise ValidationError(str(error)) from error

    @api.model
    def _booked_provision(self, employee, currency, digits):
        monthlies = self.sudo().search([
            ('employee_id', '=', employee.id),
            ('kind', '=', KIND_MONTHLY),
            ('state', '=', 'posted'),
        ])
        foreign = monthlies.filtered(lambda run: run.currency_id != currency)
        if foreign:
            raise UserError(self.env._(
                'Posted accruals for %(employee)s use %(other)s. Keep the salary currency unchanged or cancel those runs first.',
                employee=employee.name,
                other=', '.join(sorted(set(foreign.mapped('currency_id.name')))),
            ))
        total = sum(monthlies.mapped('expense_amount'))
        return float_round(total, precision_digits=digits)

    @api.model
    def _snapshot_vals(self, employee, version, kind, separation, period_start, period_end, liability, prior, movement, payout, note):
        policy = version.company_id._gcc_active_indemnity_policy()
        return {
            'employee_id': employee.id,
            'version_id': version.id,
            'company_id': employee.company_id.id,
            'policy_id': policy.id,
            'currency_id': version.gcc_salary_currency_id.id,
            'kind': kind,
            'separation_type': separation,
            'period_start': period_start,
            'period_end': period_end,
            'state': 'draft',
            'service_days': liability.service_days,
            'completed_years': liability.completed_years,
            'extra_days': liability.extra_days,
            'monthly_remuneration': liability.monthly_remuneration,
            'gross_amount': liability.gross_amount,
            'cap_applied': liability.cap_applied,
            'factor_numerator': liability.factor_numerator,
            'factor_denominator': liability.factor_denominator,
            'entitled_amount': liability.entitled_amount,
            'book_provision': prior,
            'expense_amount': movement,
            'payout_amount': payout,
            'calculation_breakdown': note,
        }

    @api.model
    def _movement_note(self, kind_label, assumption, result, prior, movement, payout, digits, currency_name):
        def amount(value):
            rounded = float_round(value, precision_digits=digits)
            return f'{rounded:.{digits}f}'

        return '\n'.join([
            result.breakdown,
            '',
            f'Run type: {kind_label}',
            f'Accounting assumption: {assumption}',
            f'Provision already booked: {amount(prior)} {currency_name}',
            f'Profit and loss movement: {amount(movement)} {currency_name}',
            f'Payout: {amount(payout)} {currency_name}',
        ])

    def _post_journal(self):
        self.ensure_one()
        company = self.company_id
        company._gcc_check_indemnity_accounts()
        legs = self._salary_legs()
        privileged = self.sudo()
        body = Markup('<pre>%s</pre>') % escape(self.calculation_breakdown or '')
        author = self.env.user.partner_id.id
        if not legs:
            privileged.write({'state': 'posted'})
            privileged.message_post(body=body, author_id=author)
            return
        company_legs = self._company_legs(legs)
        move = self.env['account.move'].sudo().with_company(company).create({
            'move_type': 'entry',
            'journal_id': company.gcc_indemnity_journal_id.id,
            'date': self.period_end,
            'ref': f'{self.name} {self.employee_id.name}',
            'company_id': company.id,
            'line_ids': [(0, 0, line) for line in company_legs],
        })
        move.action_post()
        privileged.write({'state': 'posted', 'move_id': move.id})
        privileged.message_post(body=body, author_id=author)
        move.message_post(body=body, author_id=author)

    def _salary_legs(self):
        """Signed salary-currency amounts. Positive is a debit."""
        self.ensure_one()
        company = self.company_id
        rounding = self.currency_id.rounding
        label = self.env._('EOSB %(kind)s %(employee)s', kind=self.kind, employee=self.employee_id.name)

        def signed(amount):
            return float_round(amount, precision_rounding=rounding)

        if self.kind == KIND_MONTHLY:
            movement = signed(self.expense_amount)
            if float_is_zero(movement, precision_rounding=rounding):
                return []
            return [
                (company.gcc_indemnity_expense_account_id, movement, label),
                (company.gcc_indemnity_provision_account_id, signed(-movement), label),
            ]
        book = signed(self.book_provision)
        payout = signed(self.payout_amount)
        movement = signed(self.expense_amount)
        legs = [
            (company.gcc_indemnity_provision_account_id, book, label),
            (company.gcc_indemnity_expense_account_id, movement, label),
            (company.gcc_indemnity_payout_account_id, signed(-payout), label),
        ]
        return [
            (account, amount, line_label)
            for account, amount, line_label in legs
            if not float_is_zero(amount, precision_rounding=rounding)
        ]

    def _company_legs(self, salary_legs):
        self.ensure_one()
        company_currency = self.company_id.currency_id
        rounding = company_currency.rounding
        partner_id = self.employee_id.work_contact_id.id
        converted = []
        for account, salary_amount, label in salary_legs:
            company_amount = self._to_company_currency(salary_amount)
            converted.append((account, company_amount, salary_amount, label))
        residual = 0.0
        for _account, company_amount, _salary_amount, _label in converted:
            residual = float_round(residual + company_amount, precision_rounding=rounding)
        if not float_is_zero(residual, precision_rounding=rounding):
            adjusted = []
            absorbed = False
            for account, company_amount, salary_amount, label in converted:
                if not absorbed and account == self.company_id.gcc_indemnity_expense_account_id:
                    company_amount = float_round(company_amount - residual, precision_rounding=rounding)
                    absorbed = True
                adjusted.append((account, company_amount, salary_amount, label))
            if not absorbed:
                raise UserError(self.env._(
                    'The indemnity journal entry does not balance in %s.',
                    company_currency.name,
                ))
            converted = adjusted
        lines = []
        same_currency = self.currency_id == company_currency
        for account, company_amount, salary_amount, label in converted:
            if float_is_zero(company_amount, precision_rounding=rounding):
                continue
            if float_compare(company_amount, 0.0, precision_rounding=rounding) > 0:
                debit, credit = company_amount, 0.0
            else:
                debit, credit = 0.0, float_round(-company_amount, precision_rounding=rounding)
            line = {
                'name': label,
                'account_id': account.id,
                'partner_id': partner_id,
                'debit': debit,
                'credit': credit,
            }
            if not same_currency:
                line['currency_id'] = self.currency_id.id
                line['amount_currency'] = salary_amount
            lines.append(line)
        if len(lines) < 2:
            raise UserError(self.env._('The indemnity journal entry needs both a debit and a credit.'))
        return lines

    def _to_company_currency(self, amount):
        self.ensure_one()
        amount = float_round(amount, precision_rounding=self.currency_id.rounding)
        company_currency = self.company_id.currency_id
        if self.currency_id == company_currency or float_is_zero(amount, precision_rounding=self.currency_id.rounding):
            return float_round(amount, precision_rounding=company_currency.rounding)
        has_rate = self.env['res.currency.rate'].sudo().search_count([
            ('currency_id', '=', self.currency_id.id),
            ('name', '<=', self.period_end),
            ('company_id', 'in', (False, self.company_id.id)),
        ])
        if not has_rate:
            raise UserError(self.env._(
                'Add an exchange rate for %(currency)s on or before %(day)s before posting this indemnity run.',
                currency=self.currency_id.name,
                day=self.period_end,
            ))
        return self.currency_id._convert(amount, company_currency, self.company_id, self.period_end)

    def _cancel_one(self):
        self.ensure_one()
        if self.state != 'posted':
            raise UserError(self.env._('Only a posted indemnity run can be cancelled.'))
        if self.kind == KIND_MONTHLY:
            later = self.sudo().search([
                ('id', '!=', self.id),
                ('employee_id', '=', self.employee_id.id),
                ('kind', '=', KIND_MONTHLY),
                ('state', '=', 'posted'),
                ('period_end', '>', self.period_end),
            ], limit=1)
            if later:
                raise UserError(self.env._(
                    'Cancel %(later)s before cancelling %(current)s. Later accruals depend on this provision.',
                    later=later.name,
                    current=self.name,
                ))
            settlement = self.sudo().search([
                ('employee_id', '=', self.employee_id.id),
                ('kind', '=', KIND_SETTLEMENT),
                ('state', '=', 'posted'),
            ], limit=1)
            if settlement:
                raise UserError(self.env._(
                    'Cancel settlement %(settlement)s before cancelling monthly run %(current)s.',
                    settlement=settlement.name,
                    current=self.name,
                ))
        privileged = self.sudo()
        author = self.env.user.partner_id.id
        if privileged.move_id and privileged.move_id.state == 'posted':
            reversal = privileged.move_id._reverse_moves(
                default_values_list=[{
                    'ref': self.env._('Reversal of %s', privileged.move_id.ref or self.name),
                    'date': fields.Date.context_today(self),
                }],
                cancel=True,
            )
            privileged.reversal_move_id = reversal
            reversal.message_post(
                body=self.env._('Reversal of indemnity run %s.', self.name),
                author_id=author,
            )
        privileged.state = 'cancelled'
        privileged.message_post(
            body=self.env._('Indemnity run cancelled. A posted journal entry was reversed when one existed.'),
            author_id=author,
        )
