# Part of GCC Payroll Indemnity. LGPL-3.0.

"""Redeclare contract fields on the employee.

Odoo 19 copies ``hr.version`` fields onto ``hr.employee`` through ``_inherits``.
Fields that carry an HR Manager group have to be declared again here, with the
same group and the same readonly flag, or the core payroll-field access test
rejects the module.
"""

from odoo import fields, models


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    gcc_salary_currency_id = fields.Many2one(
        related='version_id.gcc_salary_currency_id',
        readonly=False,
        inherited=True,
        groups='hr.group_hr_manager',
    )
    gcc_basic_salary = fields.Monetary(
        related='version_id.gcc_basic_salary',
        readonly=False,
        inherited=True,
        currency_field='gcc_salary_currency_id',
        groups='hr.group_hr_manager',
    )
    gcc_housing_allowance = fields.Monetary(
        related='version_id.gcc_housing_allowance',
        readonly=False,
        inherited=True,
        currency_field='gcc_salary_currency_id',
        groups='hr.group_hr_manager',
    )
    gcc_transport_allowance = fields.Monetary(
        related='version_id.gcc_transport_allowance',
        readonly=False,
        inherited=True,
        currency_field='gcc_salary_currency_id',
        groups='hr.group_hr_manager',
    )
    gcc_other_deductions = fields.Monetary(
        related='version_id.gcc_other_deductions',
        readonly=False,
        inherited=True,
        currency_field='gcc_salary_currency_id',
        groups='hr.group_hr_manager',
    )
    gcc_monthly_remuneration = fields.Monetary(
        related='version_id.gcc_monthly_remuneration',
        inherited=True,
        currency_field='gcc_salary_currency_id',
        groups='hr.group_hr_manager',
    )
    gcc_net_pay = fields.Monetary(
        related='version_id.gcc_net_pay',
        inherited=True,
        currency_field='gcc_salary_currency_id',
        groups='hr.group_hr_manager',
    )
    gcc_accrual_start_date = fields.Date(
        related='version_id.gcc_accrual_start_date',
        readonly=False,
        inherited=True,
        groups='hr.group_hr_manager',
    )
    gcc_indemnity_eligible = fields.Boolean(
        related='version_id.gcc_indemnity_eligible',
        readonly=False,
        inherited=True,
        groups='hr.group_hr_manager',
    )

    def _gcc_version_on(self, on_date):
        """Version whose effective date covers ``on_date``.

        Kuwait indemnity uses the last remuneration, so the version in force on
        the as-of date supplies the salary inputs.
        """
        self.ensure_one()
        versions = self.version_ids.sorted('date_version')
        applicable = versions.filtered(lambda version: version.date_version <= on_date)
        return (applicable[-1:] or versions[:1])
