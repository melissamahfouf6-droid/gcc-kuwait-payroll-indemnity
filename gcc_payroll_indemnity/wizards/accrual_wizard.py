# Part of GCC Payroll Indemnity. LGPL-3.0.

from odoo import fields, models
from odoo.exceptions import UserError


class GccIndemnityAccrualWizard(models.TransientModel):
    _name = 'gcc.indemnity.accrual.wizard'
    _description = 'Monthly Indemnity Accrual'

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    period_start = fields.Date(required=True, default=lambda self: fields.Date.today().replace(day=1))
    period_end = fields.Date(required=True, default=fields.Date.today)
    employee_ids = fields.Many2many(
        'hr.employee',
        string='Employees',
        domain="[('company_id', '=', company_id), ('gcc_indemnity_eligible', '=', True)]",
        help='Leave this empty to accrue every eligible employee whose contract covers the period.',
    )

    def action_accrue(self):
        self.ensure_one()
        runs = self.env['gcc.indemnity.accrual']
        runs._gcc_check_manager()
        if self.period_start > self.period_end:
            raise UserError(self.env._('The period start must be on or before the period end.'))
        employees = self.employee_ids or self._eligible_employees()
        if not employees:
            raise UserError(self.env._('No eligible employees have an indemnity accrual start on or before the period end.'))
        created = runs.browse()
        for employee in employees:
            created |= runs.accrue_month(employee, self.period_start, self.period_end)
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('Indemnity Accruals'),
            'res_model': 'gcc.indemnity.accrual',
            'view_mode': 'list,form',
            'domain': [('id', 'in', created.ids)],
            'target': 'current',
        }

    def _eligible_employees(self):
        employees = self.env['hr.employee'].search([
            ('company_id', '=', self.company_id.id),
            ('gcc_indemnity_eligible', '=', True),
            ('gcc_accrual_start_date', '!=', False),
            ('gcc_accrual_start_date', '<=', self.period_end),
        ])
        return employees.filtered(
            lambda employee: not employee.contract_date_end or employee.contract_date_end >= self.period_start
        )
