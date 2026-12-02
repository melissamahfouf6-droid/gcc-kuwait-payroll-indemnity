# Part of GCC Payroll Indemnity. LGPL-3.0.

from odoo import fields, models
from odoo.exceptions import UserError


class GccIndemnitySettlementWizard(models.TransientModel):
    _name = 'gcc.indemnity.settlement.wizard'
    _description = 'End-of-Service Settlement'

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    employee_id = fields.Many2one(
        'hr.employee',
        required=True,
        domain="[('company_id', '=', company_id)]",
    )
    departure_date = fields.Date(required=True, default=fields.Date.today)
    separation_type = fields.Selection(
        [
            ('termination', 'Employer termination'),
            ('end_of_contract', 'End of fixed term'),
            ('resignation', 'Resignation'),
            ('dismissal_for_cause', 'Dismissal for cause'),
        ],
        required=True,
        default='termination',
    )

    def action_settle(self):
        self.ensure_one()
        runs = self.env['gcc.indemnity.accrual']
        runs._gcc_check_manager()
        if self.employee_id.company_id != self.company_id:
            raise UserError(self.env._('The employee belongs to another company.'))
        accrual = runs.settle(self.employee_id, self.departure_date, self.separation_type)
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('Indemnity Settlement'),
            'res_model': 'gcc.indemnity.accrual',
            'res_id': accrual.id,
            'view_mode': 'form',
            'target': 'current',
        }
