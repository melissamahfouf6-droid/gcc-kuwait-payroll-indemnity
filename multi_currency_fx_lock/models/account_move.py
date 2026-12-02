# Part of Multi-currency FX Rate Lock. LGPL-3.0.

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.float_utils import float_compare, float_is_zero, float_round

from .fx_lock import ALLOWED_TRANSACTION_CURRENCIES, RATE_DIGITS

MOVE_GUARDED_FIELDS = frozenset({
    'fx_transaction_currency_id',
    'fx_lock_rate',
    'fx_rate_locked',
    'fx_rate_overridden',
    'fx_override_rate',
    'fx_settlement_rate',
    'invoice_currency_rate',
})


class AccountMove(models.Model):
    _inherit = 'account.move'

    fx_company_currency_id = fields.Many2one(
        'res.currency',
        related='company_currency_id',
        string='FX Company Currency',
    )
    fx_transaction_currency_id = fields.Many2one(
        'res.currency',
        string='Transaction Currency',
        domain="[('name', 'in', ('USD', 'EUR', 'KWD', 'TRY'))]",
        tracking=True,
        copy=False,
    )
    fx_lock_rate = fields.Float(
        string='Locked FX Rate',
        digits=(16, RATE_DIGITS),
        tracking=True,
        copy=False,
        help='Rate inherited from the sales or purchase order. 1 company-currency unit equals this many transaction-currency units.',
    )
    fx_rate_locked = fields.Boolean(string='FX Rate Locked', tracking=True, copy=False)
    fx_rate_overridden = fields.Boolean(
        string='FX Rate Overridden',
        tracking=True,
        copy=False,
        help='Set by Finance when this document must use a rate other than the locked commercial rate.',
    )
    fx_override_rate = fields.Float(
        string='Override FX Rate',
        digits=(16, RATE_DIGITS),
        tracking=True,
        copy=False,
    )
    fx_settlement_rate = fields.Float(
        string='Settlement FX Rate',
        digits=(16, RATE_DIGITS),
        tracking=True,
        copy=False,
        help='Rate used when the invoice or bill is settled. Leave empty to measure unrealized variance against the valuation rate.',
    )
    fx_source_document = fields.Char(string='FX Source Document', copy=False, readonly=True)
    fx_valuation_rate = fields.Float(
        string='Valuation FX Rate',
        digits=(16, RATE_DIGITS),
        compute='_compute_fx_valuation',
        help='Market rate from the company currency to the transaction currency on the invoice date.',
    )
    fx_applied_rate = fields.Float(
        string='Applied FX Rate',
        digits=(16, RATE_DIGITS),
        compute='_compute_fx_valuation',
    )
    fx_transaction_amount = fields.Monetary(
        string='Transaction Total',
        currency_field='currency_id',
        compute='_compute_fx_valuation',
    )
    fx_company_amount = fields.Monetary(
        string='Company-Currency Equivalent',
        currency_field='company_currency_id',
        compute='_compute_fx_valuation',
    )
    fx_comparison_amount = fields.Monetary(
        string='Comparison Company Amount',
        currency_field='company_currency_id',
        compute='_compute_fx_valuation',
    )
    fx_variance_amount = fields.Monetary(
        string='FX Variance',
        currency_field='company_currency_id',
        compute='_compute_fx_valuation',
        help='Locked company-currency amount minus the amount at the settlement rate, or at the valuation rate when no settlement rate is set.',
    )
    fx_variance_kind = fields.Selection(
        [('none', 'No variance'), ('unrealized', 'Unrealized'), ('realized', 'Realized')],
        string='Variance Type',
        compute='_compute_fx_valuation',
    )
    fx_variance_log = fields.Text(string='FX Variance Log', copy=False, readonly=True)
    fx_adjustment_move_id = fields.Many2one(
        'account.move',
        string='FX Adjustment Entry',
        copy=False,
        readonly=True,
        check_company=True,
    )

    @api.depends(
        'currency_id', 'company_currency_id', 'company_id', 'invoice_date', 'taxable_supply_date',
        'fx_rate_locked', 'fx_lock_rate', 'fx_rate_overridden', 'fx_override_rate',
    )
    def _compute_invoice_currency_rate(self):
        locked = self.filtered(lambda move: move.fx_rate_locked and not move.fx_rate_overridden)
        overridden = self.filtered(lambda move: move.fx_rate_locked and move.fx_rate_overridden)
        super(AccountMove, self - locked - overridden)._compute_invoice_currency_rate()
        for move in locked:
            if move.is_invoice(include_receipts=True):
                move.invoice_currency_rate = move.fx_lock_rate
        for move in overridden:
            if move.is_invoice(include_receipts=True):
                move.invoice_currency_rate = move.fx_override_rate or move.fx_lock_rate

    @api.depends(
        'amount_total', 'currency_id', 'company_currency_id', 'invoice_currency_rate',
        'expected_currency_rate', 'fx_rate_locked', 'fx_lock_rate', 'fx_rate_overridden',
        'fx_override_rate', 'fx_settlement_rate',
    )
    def _compute_fx_valuation(self):
        for move in self:
            applied = move._fx_applied_rate()
            comparison_rate, kind = move._fx_comparison_rate()
            transaction_amount = move.amount_total if move.is_invoice(include_receipts=True) else 0.0
            company_amount = move._fx_amount_in_company(transaction_amount, applied)
            comparison_amount = move._fx_amount_in_company(transaction_amount, comparison_rate)
            variance = float_round(
                company_amount - comparison_amount,
                precision_rounding=move._fx_company_rounding(),
            )
            move.fx_valuation_rate = move.expected_currency_rate or 0.0
            move.fx_applied_rate = applied
            move.fx_transaction_amount = transaction_amount
            move.fx_company_amount = company_amount
            move.fx_comparison_amount = comparison_amount
            move.fx_variance_amount = variance
            if move.fx_rate_locked and not float_is_zero(variance, precision_rounding=move._fx_company_rounding()):
                move.fx_variance_kind = kind
            else:
                move.fx_variance_kind = 'none'

    def _fx_applied_rate(self):
        self.ensure_one()
        if self.fx_rate_locked and self.fx_rate_overridden and not self._fx_is_zero(self.fx_override_rate):
            return self.fx_override_rate
        if self.fx_rate_locked and not self._fx_is_zero(self.fx_lock_rate):
            return self.fx_lock_rate
        return self.invoice_currency_rate or 0.0

    def _fx_comparison_rate(self):
        self.ensure_one()
        if not self._fx_is_zero(self.fx_settlement_rate):
            return self.fx_settlement_rate, 'realized'
        return self.expected_currency_rate or 0.0, 'unrealized'

    def _fx_company_rounding(self):
        self.ensure_one()
        currency = self.company_currency_id or self.company_id.currency_id
        return currency.rounding if currency else 0.01

    def _fx_amount_in_company(self, amount, rate):
        self.ensure_one()
        if self._fx_is_zero(rate):
            return 0.0
        return float_round((amount or 0.0) / rate, precision_rounding=self._fx_company_rounding())

    @api.model
    def _fx_is_zero(self, amount):
        return float_is_zero(amount or 0.0, precision_digits=RATE_DIGITS)

    @api.model
    def _fx_check_override_group(self):
        if self.env.su:
            return
        if not self.env.user.has_group('multi_currency_fx_lock.group_fx_rate_override'):
            raise AccessError(self.env._(
                'Only Finance users in FX Rate Lock and Override can unlock a rate or book a different invoice rate.'
            ))

    def _fx_vals_need_guard(self, vals):
        guarded = MOVE_GUARDED_FIELDS & set(vals)
        if not guarded:
            return False
        if guarded <= {'invoice_currency_rate'} and not any(move.fx_rate_locked for move in self):
            return False
        return True

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.context.get('fx_lock_propagation'):
            if any(MOVE_GUARDED_FIELDS & set(vals) - {'invoice_currency_rate'} for vals in vals_list):
                self._fx_check_override_group()
        moves = super().create(vals_list)
        if self.env.context.get('fx_lock_propagation'):
            for move in moves.filtered('fx_rate_locked'):
                move.message_post(body=move._fx_propagation_message())
        return moves

    def write(self, vals):
        if self._fx_vals_need_guard(vals):
            self._fx_check_override_group()
        if 'invoice_currency_rate' in vals and any(move.fx_rate_locked for move in self):
            vals = dict(vals)
            vals.setdefault('fx_rate_overridden', True)
            vals.setdefault('fx_override_rate', vals['invoice_currency_rate'])
        result = super().write(vals)
        if vals.get('fx_rate_overridden'):
            for move in self:
                move.message_post(body=move._fx_override_message())
        return result

    def refresh_invoice_currency_rate(self):
        locked = self.filtered('fx_rate_locked')
        if locked:
            locked._fx_check_override_group()
            for move in locked:
                move.write({
                    'fx_rate_overridden': True,
                    'fx_override_rate': move.expected_currency_rate,
                })
        return super(AccountMove, self - locked).refresh_invoice_currency_rate()

    @api.constrains(
        'fx_lock_rate', 'fx_override_rate', 'fx_settlement_rate', 'fx_rate_locked',
        'fx_rate_overridden', 'fx_transaction_currency_id', 'currency_id', 'company_id',
    )
    def _check_fx_rates(self):
        for move in self:
            move._fx_validate_rates()

    def _fx_validate_rates(self):
        self.ensure_one()
        currency = self.fx_transaction_currency_id
        if currency and currency.name not in ALLOWED_TRANSACTION_CURRENCIES:
            raise ValidationError(self.env._(
                'Transaction currency must be USD, EUR, KWD, or TRY. %(code)s is not accepted.',
                code=currency.name,
            ))
        for label, rate in (
            (self.env._('The locked exchange rate'), self.fx_lock_rate),
            (self.env._('The override exchange rate'), self.fx_override_rate),
            (self.env._('The settlement exchange rate'), self.fx_settlement_rate),
        ):
            if float_compare(rate or 0.0, 0.0, precision_digits=RATE_DIGITS) < 0:
                raise ValidationError(self.env._('%s must be greater than zero.', label))
        if self.fx_rate_overridden and self._fx_is_zero(self.fx_override_rate):
            raise ValidationError(self.env._('The override exchange rate must be greater than zero.'))
        if not self.fx_rate_locked:
            return
        if not currency:
            raise ValidationError(self.env._('A locked invoice needs its original transaction currency.'))
        if self._fx_is_zero(self.fx_lock_rate):
            raise ValidationError(self.env._('The locked exchange rate must be greater than zero.'))
        if self.currency_id and self.currency_id != currency:
            raise ValidationError(self.env._(
                'Invoice currency %(invoice)s must stay equal to the locked transaction currency %(locked)s.',
                invoice=self.currency_id.name,
                locked=currency.name,
            ))
        company_currency = self.company_currency_id
        if company_currency and currency == company_currency and float_compare(self.fx_lock_rate, 1.0, precision_digits=RATE_DIGITS) != 0:
            raise ValidationError(self.env._(
                'When the transaction currency is the company currency %(code)s, the locked rate must be 1.',
                code=company_currency.name,
            ))

    def _fx_propagation_message(self):
        self.ensure_one()
        return self.env._(
            'Locked FX rate propagated from %(origin)s.\n'
            'Transaction total: %(transaction_amount)s %(transaction)s\n'
            'Company equivalent: %(company_amount)s %(company)s\n'
            'Rate: 1 %(company)s = %(rate)s %(transaction)s',
            origin=self.fx_source_document or self.invoice_origin or '',
            transaction_amount=self._fx_format(self.fx_transaction_amount, self.currency_id),
            company_amount=self._fx_format(self.fx_company_amount, self.company_currency_id),
            transaction=self.currency_id.name or '',
            company=(self.company_currency_id.name or ''),
            rate=f'{(self.fx_lock_rate or 0.0):.{RATE_DIGITS}f}',
        )

    def _fx_override_message(self):
        self.ensure_one()
        return self.env._(
            'Finance overrode the locked FX rate.\n'
            'Locked rate: %(locked)s\n'
            'Applied rate: %(applied)s\n'
            'Transaction currency remains %(transaction)s.',
            locked=f'{(self.fx_lock_rate or 0.0):.{RATE_DIGITS}f}',
            applied=f'{(self._fx_applied_rate() or 0.0):.{RATE_DIGITS}f}',
            transaction=self.currency_id.name or '',
        )

    def _fx_format(self, amount, currency):
        digits = currency.decimal_places if currency else 2
        rounded = float_round(amount or 0.0, precision_digits=digits)
        return f'{rounded:.{digits}f}'

    def _fx_variance_message(self):
        self.ensure_one()
        kind = dict(self._fields['fx_variance_kind'].selection).get(self.fx_variance_kind, '')
        return self.env._(
            'FX variance (%(kind)s).\n'
            'Transaction: %(transaction_amount)s %(transaction)s\n'
            'Applied company equivalent: %(company_amount)s %(company)s at rate %(applied)s\n'
            'Comparison company equivalent: %(comparison_amount)s %(company)s at rate %(comparison)s\n'
            'Variance: %(variance)s %(company)s',
            kind=kind,
            transaction_amount=self._fx_format(self.fx_transaction_amount, self.currency_id),
            company_amount=self._fx_format(self.fx_company_amount, self.company_currency_id),
            comparison_amount=self._fx_format(self.fx_comparison_amount, self.company_currency_id),
            variance=self._fx_format(self.fx_variance_amount, self.company_currency_id),
            transaction=self.currency_id.name or '',
            company=self.company_currency_id.name or '',
            applied=f'{(self.fx_applied_rate or 0.0):.{RATE_DIGITS}f}',
            comparison=f'{(self.fx_settlement_rate or self.fx_valuation_rate or 0.0):.{RATE_DIGITS}f}',
        )

    def action_log_fx_variance(self):
        """Write the variance breakdown on the document. Does not post an entry."""
        self._fx_check_override_group()
        for move in self:
            note = move._fx_variance_message()
            move.fx_variance_log = note
            move.message_post(body=note)
        return True

    def _fx_counterpart_account(self):
        self.ensure_one()
        lines = self.line_ids.filtered(
            lambda line: line.account_id.account_type in ('asset_receivable', 'liability_payable')
        )
        return lines[:1].account_id

    def _prepare_fx_adjustment_move(self):
        """Balanced company-currency entry that recognizes the FX variance.

        Extensions can override this hook. The method does not create or post
        the entry. A positive variance means the locked rate carries a larger
        company-currency amount than the comparison rate, so the adjustment
        debits exchange expense. A negative variance credits exchange income.
        """
        self.ensure_one()
        company = self.company_id
        variance = float_round(self.fx_variance_amount, precision_rounding=self._fx_company_rounding())
        amount = float_round(abs(variance), precision_rounding=self._fx_company_rounding())
        rounding = self._fx_company_rounding()
        if float_is_zero(amount, precision_rounding=rounding):
            return {
                'company_id': company.id,
                'currency_id': company.currency_id.id,
                'ref': self.env._('FX adjustment %s', self.name or self.fx_source_document or ''),
                'line_ids': [],
                'amount': 0.0,
                'variance_kind': self.fx_variance_kind,
            }
        loss = company.expense_currency_exchange_account_id
        gain = company.income_currency_exchange_account_id
        counterpart = self._fx_counterpart_account()
        if float_compare(variance, 0.0, precision_rounding=rounding) > 0:
            debit_account, credit_account = loss, counterpart
        else:
            debit_account, credit_account = counterpart, gain
        label = self.env._(
            'FX %(kind)s variance %(origin)s',
            kind=self.fx_variance_kind,
            origin=self.fx_source_document or self.name or '',
        )
        lines = []
        for account, debit, credit in (
            (debit_account, amount, 0.0),
            (credit_account, 0.0, amount),
        ):
            lines.append({
                'name': label,
                'account_id': account.id if account else False,
                'debit': debit,
                'credit': credit,
                'currency_id': company.currency_id.id,
                'partner_id': self.partner_id.id,
            })
        return {
            'move_type': 'entry',
            'company_id': company.id,
            'currency_id': company.currency_id.id,
            'ref': self.env._('FX adjustment %s', self.name or self.fx_source_document or ''),
            'journal_id': company.currency_exchange_journal_id.id if company.currency_exchange_journal_id else False,
            'line_ids': lines,
            'amount': amount,
            'variance_kind': self.fx_variance_kind,
        }

    def action_create_fx_adjustment(self):
        """Create a draft adjustment entry from the variance hook."""
        self._fx_check_override_group()
        created = self.env['account.move']
        for move in self:
            payload = move._prepare_fx_adjustment_move()
            if float_is_zero(payload['amount'], precision_rounding=move._fx_company_rounding()):
                raise UserError(self.env._('There is no FX variance to adjust on %s.', move.display_name))
            missing = [
                line['name'] for line in payload['line_ids'] if not line['account_id']
            ]
            if missing or not payload.get('journal_id'):
                raise UserError(self.env._(
                    'Set the exchange gain account, exchange loss account, and exchange journal on the company '
                    'before creating an FX adjustment.'
                ))
            adjustment = self.env['account.move'].sudo().create({
                'move_type': 'entry',
                'company_id': payload['company_id'],
                'currency_id': payload['currency_id'],
                'journal_id': payload['journal_id'],
                'ref': payload['ref'],
                'line_ids': [(0, 0, line) for line in payload['line_ids']],
            })
            move.fx_adjustment_move_id = adjustment
            note = move._fx_variance_message()
            move.fx_variance_log = note
            move.message_post(body=note)
            adjustment.message_post(body=note)
            created |= adjustment
        return created
