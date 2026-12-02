# Part of GCC Payroll Indemnity. LGPL-3.0.

from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    gcc_indemnity_journal_id = fields.Many2one(
        related='company_id.gcc_indemnity_journal_id',
        readonly=False,
    )
    gcc_indemnity_expense_account_id = fields.Many2one(
        related='company_id.gcc_indemnity_expense_account_id',
        readonly=False,
    )
    gcc_indemnity_provision_account_id = fields.Many2one(
        related='company_id.gcc_indemnity_provision_account_id',
        readonly=False,
    )
    gcc_indemnity_payout_account_id = fields.Many2one(
        related='company_id.gcc_indemnity_payout_account_id',
        readonly=False,
    )
