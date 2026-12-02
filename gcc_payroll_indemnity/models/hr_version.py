# Part of GCC Payroll Indemnity. LGPL-3.0.

"""Salary structure on the Odoo 19 contract record.

Odoo 19 merged ``hr_contract`` into ``hr`` and replaced ``hr.contract`` with
``hr.version``. ``hr.employee`` inherits that version, so these fields are the
contract salary structure the indemnity engine reads.
"""

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.float_utils import float_compare, float_round

ALLOWED_SALARY_CURRENCIES = ('KWD', 'USD', 'EUR')
GCC_AMOUNT_FIELDS = (
    'gcc_basic_salary',
    'gcc_housing_allowance',
    'gcc_transport_allowance',
    'gcc_other_deductions',
)


class HrVersion(models.Model):
    _inherit = 'hr.version'

    gcc_salary_currency_id = fields.Many2one(
        'res.currency',
        string='Salary Currency',
        default=lambda self: self._default_gcc_salary_currency(),
        domain="[('name', 'in', ('KWD', 'USD', 'EUR'))]",
        groups='hr.group_hr_manager',
        tracking=True,
        help='Indemnity and WPS amounts are denominated in this currency. Kuwait, US dollar, and euro are accepted.',
    )
    gcc_basic_salary = fields.Monetary(
        string='Basic Salary',
        currency_field='gcc_salary_currency_id',
        groups='hr.group_hr_manager',
        tracking=True,
        help='Monthly basic salary used as part of the end-of-service remuneration.',
    )
    gcc_housing_allowance = fields.Monetary(
        string='Housing Allowance',
        currency_field='gcc_salary_currency_id',
        groups='hr.group_hr_manager',
        tracking=True,
    )
    gcc_transport_allowance = fields.Monetary(
        string='Transport Allowance',
        currency_field='gcc_salary_currency_id',
        groups='hr.group_hr_manager',
        tracking=True,
    )
    gcc_other_deductions = fields.Monetary(
        string='Other Deductions',
        currency_field='gcc_salary_currency_id',
        groups='hr.group_hr_manager',
        tracking=True,
        help='Deductions subtracted from gross pay for the WPS summary. Indemnity is calculated on gross remuneration, before these deductions.',
    )
    gcc_monthly_remuneration = fields.Monetary(
        string='Monthly Remuneration',
        currency_field='gcc_salary_currency_id',
        compute='_compute_gcc_pay',
        store=True,
        groups='hr.group_hr_manager',
        help='Basic salary plus housing and transport. This is the indemnity calculation base.',
    )
    gcc_net_pay = fields.Monetary(
        string='Net Pay',
        currency_field='gcc_salary_currency_id',
        compute='_compute_gcc_pay',
        store=True,
        groups='hr.group_hr_manager',
    )
    gcc_accrual_start_date = fields.Date(
        string='Indemnity Accrual Start',
        groups='hr.group_hr_manager',
        tracking=True,
        help='First day counted toward end-of-service tenure. It must fall inside the contract dates.',
    )
    gcc_indemnity_eligible = fields.Boolean(
        string='Eligible for End-of-Service Indemnity',
        default=True,
        groups='hr.group_hr_manager',
        tracking=True,
    )

    _gcc_basic_non_negative = models.Constraint(
        'CHECK(gcc_basic_salary IS NULL OR gcc_basic_salary >= 0)',
        'Basic salary cannot be negative.',
    )
    _gcc_housing_non_negative = models.Constraint(
        'CHECK(gcc_housing_allowance IS NULL OR gcc_housing_allowance >= 0)',
        'Housing allowance cannot be negative.',
    )
    _gcc_transport_non_negative = models.Constraint(
        'CHECK(gcc_transport_allowance IS NULL OR gcc_transport_allowance >= 0)',
        'Transport allowance cannot be negative.',
    )
    _gcc_deductions_non_negative = models.Constraint(
        'CHECK(gcc_other_deductions IS NULL OR gcc_other_deductions >= 0)',
        'Deductions cannot be negative.',
    )
    _gcc_accrual_after_contract = models.Constraint(
        'CHECK(gcc_accrual_start_date IS NULL OR contract_date_start IS NULL '
        'OR gcc_accrual_start_date >= contract_date_start)',
        'Indemnity accrual cannot start before the contract.',
    )
    _gcc_accrual_before_contract_end = models.Constraint(
        'CHECK(gcc_accrual_start_date IS NULL OR contract_date_end IS NULL '
        'OR gcc_accrual_start_date <= contract_date_end)',
        'Indemnity accrual cannot start after the contract ends.',
    )

    @api.model
    def _default_gcc_salary_currency(self):
        kwd = self.env.ref('base.KWD', raise_if_not_found=False)
        if kwd:
            return kwd.id
        return self.env.company.currency_id.id

    @api.model
    def _get_whitelist_fields_from_template(self):
        whitelist = super()._get_whitelist_fields_from_template()
        return whitelist + [
            'gcc_salary_currency_id',
            'gcc_basic_salary',
            'gcc_housing_allowance',
            'gcc_transport_allowance',
            'gcc_other_deductions',
            'gcc_accrual_start_date',
            'gcc_indemnity_eligible',
        ]

    @api.depends(
        'gcc_basic_salary',
        'gcc_housing_allowance',
        'gcc_transport_allowance',
        'gcc_other_deductions',
        'gcc_salary_currency_id',
    )
    def _compute_gcc_pay(self):
        for version in self:
            rounding = version._gcc_rounding()
            gross = float_round(
                (version.gcc_basic_salary or 0.0)
                + (version.gcc_housing_allowance or 0.0)
                + (version.gcc_transport_allowance or 0.0),
                precision_rounding=rounding,
            )
            version.gcc_monthly_remuneration = gross
            version.gcc_net_pay = float_round(
                gross - (version.gcc_other_deductions or 0.0),
                precision_rounding=rounding,
            )

    def _gcc_rounding(self):
        self.ensure_one()
        currency = self.gcc_salary_currency_id or self.company_id.currency_id
        return currency.rounding if currency else 0.01

    def _gcc_precision_digits(self):
        self.ensure_one()
        currency = self.gcc_salary_currency_id or self.company_id.currency_id
        return currency.decimal_places if currency else 2

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._gcc_validate_vals(vals)
        return super().create(vals_list)

    def write(self, vals):
        watched = set(GCC_AMOUNT_FIELDS) | {
            'gcc_salary_currency_id', 'gcc_accrual_start_date', 'contract_date_start', 'contract_date_end',
        }
        if watched.intersection(vals):
            for version in self:
                merged = version._gcc_merged_vals(vals)
                self._gcc_validate_components(**merged)
        return super().write(vals)

    @api.constrains(
        'gcc_basic_salary',
        'gcc_housing_allowance',
        'gcc_transport_allowance',
        'gcc_other_deductions',
        'gcc_salary_currency_id',
        'gcc_accrual_start_date',
        'contract_date_start',
        'contract_date_end',
    )
    def _check_gcc_salary_structure(self):
        for version in self:
            version._gcc_validate_components(
                basic=version.gcc_basic_salary,
                housing=version.gcc_housing_allowance,
                transport=version.gcc_transport_allowance,
                deductions=version.gcc_other_deductions,
                currency=version.gcc_salary_currency_id,
                accrual_start=version.gcc_accrual_start_date,
                contract_start=version.contract_date_start,
                contract_end=version.contract_date_end,
            )

    @api.model
    def _gcc_validate_vals(self, vals):
        currency = self.env['res.currency'].browse(vals.get('gcc_salary_currency_id')) if vals.get('gcc_salary_currency_id') else self.env['res.currency'].browse(self._default_gcc_salary_currency())
        self._gcc_validate_components(
            basic=vals.get('gcc_basic_salary', 0.0),
            housing=vals.get('gcc_housing_allowance', 0.0),
            transport=vals.get('gcc_transport_allowance', 0.0),
            deductions=vals.get('gcc_other_deductions', 0.0),
            currency=currency,
            accrual_start=fields.Date.to_date(vals.get('gcc_accrual_start_date')) if vals.get('gcc_accrual_start_date') else False,
            contract_start=fields.Date.to_date(vals.get('contract_date_start')) if vals.get('contract_date_start') else False,
            contract_end=fields.Date.to_date(vals.get('contract_date_end')) if vals.get('contract_date_end') else False,
        )

    def _gcc_merged_vals(self, vals):
        self.ensure_one()
        currency = self.gcc_salary_currency_id
        if 'gcc_salary_currency_id' in vals:
            currency = self.env['res.currency'].browse(vals['gcc_salary_currency_id'])

        def _date(field_name):
            if field_name in vals:
                return fields.Date.to_date(vals[field_name]) if vals[field_name] else False
            return self[field_name]

        return {
            'basic': vals.get('gcc_basic_salary', self.gcc_basic_salary),
            'housing': vals.get('gcc_housing_allowance', self.gcc_housing_allowance),
            'transport': vals.get('gcc_transport_allowance', self.gcc_transport_allowance),
            'deductions': vals.get('gcc_other_deductions', self.gcc_other_deductions),
            'currency': currency,
            'accrual_start': _date('gcc_accrual_start_date'),
            'contract_start': _date('contract_date_start'),
            'contract_end': _date('contract_date_end'),
        }

    @api.model
    def _gcc_validate_components(self, basic, housing, transport, deductions, currency, accrual_start, contract_start, contract_end):
        rounding = currency.rounding if currency else 0.01
        amounts = (
            ('Basic salary', basic or 0.0),
            ('Housing allowance', housing or 0.0),
            ('Transport allowance', transport or 0.0),
            ('Other deductions', deductions or 0.0),
        )
        for label, amount in amounts:
            if float_compare(amount, 0.0, precision_rounding=rounding) < 0:
                raise ValidationError(self.env._('%s cannot be negative.', label))
        gross = float_round(
            (basic or 0.0) + (housing or 0.0) + (transport or 0.0),
            precision_rounding=rounding,
        )
        net = float_round(gross - (deductions or 0.0), precision_rounding=rounding)
        if float_compare(net, 0.0, precision_rounding=rounding) < 0:
            raise ValidationError(self.env._(
                'Other deductions cannot exceed basic salary plus housing and transport allowances.'
            ))
        if currency and currency.name not in ALLOWED_SALARY_CURRENCIES:
            raise ValidationError(self.env._(
                'Salary currency must be KWD, USD, or EUR. %s is not accepted by this payroll engine.',
                currency.name,
            ))
        if accrual_start and contract_start and accrual_start < contract_start:
            raise ValidationError(self.env._(
                'Indemnity accrual start %(accrual)s cannot be earlier than the contract start %(contract)s.',
                accrual=accrual_start,
                contract=contract_start,
            ))
        if accrual_start and contract_end and accrual_start > contract_end:
            raise ValidationError(self.env._(
                'Indemnity accrual start %(accrual)s cannot be later than the contract end %(contract)s.',
                accrual=accrual_start,
                contract=contract_end,
            ))
