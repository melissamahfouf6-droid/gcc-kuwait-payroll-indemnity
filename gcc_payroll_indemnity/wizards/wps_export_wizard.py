# Part of GCC Payroll Indemnity. LGPL-3.0.

import base64
import csv
import io

from odoo import fields, models
from odoo.exceptions import UserError
from odoo.tools.float_utils import float_round


class GccWpsExportWizard(models.TransientModel):
    _name = 'gcc.wps.export.wizard'
    _description = 'WPS Salary Summary Export'

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    period_start = fields.Date(required=True, default=lambda self: fields.Date.today().replace(day=1))
    period_end = fields.Date(required=True, default=fields.Date.today)
    employee_ids = fields.Many2many(
        'hr.employee',
        string='Employees',
        domain="[('company_id', '=', company_id)]",
        help='Leave this empty to include every employee whose contract covers the pay period.',
    )
    file_data = fields.Binary(readonly=True, attachment=False)
    file_name = fields.Char(readonly=True)

    def action_export(self):
        """Build a WPS-style CSV of net pay and IBAN references.

        This is a payroll summary for the bank file, not the Central Bank of
        Kuwait fixed-width SIF. Net pay is gross remuneration minus the other
        deductions stored on the contract. Indemnity itself is not deducted.
        """
        self.ensure_one()
        self.env['gcc.indemnity.accrual']._gcc_check_manager()
        if self.period_start > self.period_end:
            raise UserError(self.env._('The period start must be on or before the period end.'))
        employees = self.employee_ids or self._employees_in_period()
        if not employees:
            raise UserError(self.env._('No employees are in contract for this pay period.'))
        content = self._render_csv(employees)
        self.write({
            'file_data': base64.b64encode(content),
            'file_name': f'wps_summary_{self.period_start.isoformat()}_{self.period_end.isoformat()}.csv',
        })
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('WPS Salary Summary'),
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
        }

    def _employees_in_period(self):
        employees = self.env['hr.employee'].search([
            ('company_id', '=', self.company_id.id),
            ('gcc_accrual_start_date', '!=', False),
            ('gcc_accrual_start_date', '<=', self.period_end),
        ])
        return employees.filtered(
            lambda employee: not employee.contract_date_end or employee.contract_date_end >= self.period_start
        )

    def _render_csv(self, employees):
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow([
            'Employee Code',
            'Employee Name',
            'Civil ID',
            'Bank',
            'IBAN',
            'BIC',
            'Currency',
            'Basic',
            'Housing',
            'Transport',
            'Deductions',
            'Net Pay',
            'Indemnity Accrued This Period',
            'Provision Balance',
            'Bank Status',
        ])
        runs = self.env['gcc.indemnity.accrual'].sudo()
        for employee in employees.sorted(lambda person: person.name or ''):
            version = employee._gcc_version_on(self.period_end)
            currency = version.gcc_salary_currency_id or employee.company_id.currency_id
            digits = currency.decimal_places if currency else 2
            bank = employee.sudo().primary_bank_account_id
            iban = ''
            status = 'Missing bank account'
            if bank:
                if bank.acc_type == 'iban':
                    iban = (bank.acc_number or '').replace(' ', '')
                    status = 'OK'
                else:
                    status = 'Account is not an IBAN'
            period_runs = runs.search([
                ('employee_id', '=', employee.id),
                ('company_id', '=', self.company_id.id),
                ('kind', '=', 'monthly'),
                ('state', '=', 'posted'),
                ('period_end', '>=', self.period_start),
                ('period_end', '<=', self.period_end),
                ('currency_id', '=', currency.id),
            ])
            provision_runs = runs.search([
                ('employee_id', '=', employee.id),
                ('company_id', '=', self.company_id.id),
                ('kind', '=', 'monthly'),
                ('state', '=', 'posted'),
                ('period_end', '<=', self.period_end),
                ('currency_id', '=', currency.id),
            ])
            writer.writerow([
                employee.barcode or str(employee.id),
                employee.name or '',
                version.identification_id or '',
                bank.bank_id.name if bank and bank.bank_id else '',
                iban,
                bank.bank_id.bic if bank and bank.bank_id else '',
                currency.name or '',
                self._amount(version.gcc_basic_salary, digits),
                self._amount(version.gcc_housing_allowance, digits),
                self._amount(version.gcc_transport_allowance, digits),
                self._amount(version.gcc_other_deductions, digits),
                self._amount(version.gcc_net_pay, digits),
                self._amount(sum(period_runs.mapped('expense_amount')), digits),
                self._amount(sum(provision_runs.mapped('expense_amount')), digits),
                status,
            ])
        return buffer.getvalue().encode('utf-8-sig')

    @staticmethod
    def _amount(value, digits):
        rounded = float_round(value or 0.0, precision_digits=digits)
        return f'{rounded:.{digits}f}'
