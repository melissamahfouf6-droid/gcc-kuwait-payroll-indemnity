# Part of GCC Payroll Indemnity. LGPL-3.0.

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

KUWAIT_POLICY_CODE = 'kw_law_6_2010'


class ResCompany(models.Model):
    _inherit = 'res.company'

    gcc_indemnity_journal_id = fields.Many2one(
        'account.journal',
        string='Indemnity Journal',
        domain="[('type', '=', 'general'), ('company_id', '=', id)]",
        help='Miscellaneous journal used for monthly indemnity accruals and final settlements.',
    )
    gcc_indemnity_expense_account_id = fields.Many2one(
        'account.account',
        string='Indemnity Expense Account',
        domain="[('account_type', 'in', ('expense', 'expense_direct_cost')), ('company_ids', 'in', id)]",
        help='Debited when the provision increases, and credited when a resignation or dismissal releases it.',
    )
    gcc_indemnity_provision_account_id = fields.Many2one(
        'account.account',
        string='Indemnity Provision Account',
        domain="[('account_type', 'in', ('liability_current', 'liability_non_current')), ('company_ids', 'in', id)]",
        help='Balance-sheet liability that accumulates the Article 51 indemnity.',
    )
    gcc_indemnity_payout_account_id = fields.Many2one(
        'account.account',
        string='Indemnity Payout Account',
        domain="[('company_ids', 'in', id)]",
        help='Credited on settlement. Use a bank or a salary payable account.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        companies = super().create(vals_list)
        companies._gcc_ensure_indemnity_policy()
        return companies

    def _gcc_ensure_indemnity_policy(self):
        policy_model = self.env['gcc.indemnity.policy'].sudo()
        tier_commands, band_commands = policy_model._kuwait_create_commands()
        for company in self:
            existing = policy_model.search([
                ('company_id', '=', company.id),
                ('code', '=', KUWAIT_POLICY_CODE),
            ], limit=1)
            if existing:
                continue
            policy_model.create({
                'name': 'Kuwait Labor Law 6/2010 — End of Service',
                'code': KUWAIT_POLICY_CODE,
                'company_id': company.id,
                'day_basis': 30,
                'cap_months': 18.0,
                'note': (
                    'Article 51: 15 days of remuneration for each of the first five years '
                    'and one month thereafter, capped at 18 months. '
                    'Article 53: resignation pays nothing before 3 years, one half through '
                    '5 years, two thirds before 10 years, and the full amount from 10 years. '
                    'Monthly provision assumes the employer terminates the contract.'
                ),
                'tier_ids': tier_commands,
                'band_ids': band_commands,
            })

    def _gcc_active_indemnity_policy(self):
        self.ensure_one()
        self._gcc_ensure_indemnity_policy()
        policy = self.env['gcc.indemnity.policy'].search([
            ('company_id', '=', self.id),
            ('active', '=', True),
        ], limit=1)
        if not policy:
            raise UserError(self.env._(
                'Company %s has no active end-of-service policy.',
                self.name,
            ))
        return policy

    def _gcc_check_indemnity_accounts(self):
        self.ensure_one()
        missing = []
        if not self.gcc_indemnity_journal_id:
            missing.append(self.env._('indemnity journal'))
        if not self.gcc_indemnity_expense_account_id:
            missing.append(self.env._('expense account'))
        if not self.gcc_indemnity_provision_account_id:
            missing.append(self.env._('provision account'))
        if not self.gcc_indemnity_payout_account_id:
            missing.append(self.env._('payout account'))
        if missing:
            raise UserError(self.env._(
                'Set the %(missing)s on %(company)s before posting indemnity entries. '
                'The fields are on the company and under Employees → Configuration → Settings.',
                missing=', '.join(missing),
                company=self.name,
            ))
        journal = self.gcc_indemnity_journal_id
        if journal.company_id != self:
            raise ValidationError(self.env._('The indemnity journal belongs to another company.'))
        for account, label in (
            (self.gcc_indemnity_expense_account_id, self.env._('expense account')),
            (self.gcc_indemnity_provision_account_id, self.env._('provision account')),
            (self.gcc_indemnity_payout_account_id, self.env._('payout account')),
        ):
            if self not in account.company_ids:
                raise ValidationError(self.env._(
                    'The indemnity %(label)s is not available to %(company)s.',
                    label=label,
                    company=self.name,
                ))

    @api.constrains(
        'gcc_indemnity_journal_id',
        'gcc_indemnity_expense_account_id',
        'gcc_indemnity_provision_account_id',
        'gcc_indemnity_payout_account_id',
    )
    def _check_gcc_indemnity_accounts_company(self):
        for company in self:
            if company.gcc_indemnity_journal_id and company.gcc_indemnity_journal_id.company_id != company:
                raise ValidationError(self.env._('The indemnity journal belongs to another company.'))
            for account in company.gcc_indemnity_expense_account_id | company.gcc_indemnity_provision_account_id | company.gcc_indemnity_payout_account_id:
                if account and company not in account.company_ids:
                    raise ValidationError(self.env._(
                        'Account %s is not shared with this company.',
                        account.display_name,
                    ))
