# Part of GCC Payroll Indemnity. LGPL-3.0.

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.float_utils import float_compare

from odoo.addons.gcc_payroll_indemnity.services.indemnity_calculator import (
    BandSpec,
    IndemnityError,
    TierSpec,
    assert_policy_complete,
    kuwait_bands,
    kuwait_tiers,
)


class GccIndemnityPolicy(models.Model):
    _name = 'gcc.indemnity.policy'
    _description = 'GCC End-of-Service Policy'
    _order = 'company_id, id'

    name = fields.Char(required=True)
    code = fields.Char(required=True, index=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', required=True, index=True, default=lambda self: self.env.company)
    day_basis = fields.Integer(
        string='Wage Day Basis',
        required=True,
        default=30,
        help='Divisor that turns a monthly wage into a daily wage. Kuwait practice uses 30 (15 days = half a month) or 26 working days.',
    )
    cap_months = fields.Float(
        string='Cap (months of remuneration)',
        required=True,
        default=18.0,
        digits=(16, 2),
        help='Article 51 caps the indemnity at one and a half years of remuneration, which is 18 months.',
    )
    tier_ids = fields.One2many('gcc.indemnity.tier', 'policy_id', string='Tenure Tiers')
    band_ids = fields.One2many('gcc.indemnity.resignation.band', 'policy_id', string='Resignation Bands')
    note = fields.Text()

    _gcc_one_policy_code_per_company = models.UniqueIndex(
        '(company_id, code) WHERE active = TRUE',
        'Each company can have only one active indemnity policy with this code.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        policies = super().create(vals_list)
        policies._gcc_check_schedule()
        return policies

    def write(self, vals):
        policies = super().write(vals)
        if {'tier_ids', 'band_ids', 'day_basis', 'cap_months'} & set(vals):
            self._gcc_check_schedule()
        return policies

    @api.constrains('day_basis', 'cap_months')
    def _check_day_basis_and_cap(self):
        for policy in self:
            if policy.day_basis < 1 or policy.day_basis > 366:
                raise ValidationError(self.env._('The wage day basis must be between 1 and 366.'))
            if float_compare(policy.cap_months, 0.0, precision_digits=2) <= 0:
                raise ValidationError(self.env._('The indemnity cap must be greater than zero months.'))

    def _gcc_check_schedule(self):
        for policy in self:
            if not policy.tier_ids or not policy.band_ids:
                raise ValidationError(self.env._(
                    'Policy %s needs tenure tiers and resignation bands before it can be used.',
                    policy.name,
                ))
            try:
                assert_policy_complete(policy._tier_specs(), policy._band_specs())
            except IndemnityError as error:
                raise ValidationError(str(error)) from error

    @api.constrains('company_id', 'active')
    def _check_single_active_policy(self):
        for policy in self.filtered('active'):
            duplicate = self.search([
                ('id', '!=', policy.id),
                ('company_id', '=', policy.company_id.id),
                ('active', '=', True),
            ], limit=1)
            if duplicate:
                raise ValidationError(self.env._(
                    '%(company)s already has an active indemnity policy (%(other)s). Archive it before activating another.',
                    company=policy.company_id.name,
                    other=duplicate.name,
                ))

    def _tier_specs(self):
        self.ensure_one()
        return tuple(
            TierSpec(
                year_from=tier.year_from,
                year_to=tier.year_to if not tier.open_ended else None,
                days_per_year=tier.days_per_year,
            )
            for tier in self.tier_ids.sorted(lambda tier: (tier.sequence, tier.year_from, tier.id))
        )

    def _band_specs(self):
        self.ensure_one()
        return tuple(
            BandSpec(
                from_years=band.from_years,
                from_inclusive=band.from_inclusive,
                to_years=None if band.open_ended else band.to_years,
                to_inclusive=band.to_inclusive,
                numerator=band.factor_numerator,
                denominator=band.factor_denominator,
            )
            for band in self.band_ids.sorted(lambda band: (band.sequence, band.from_years, band.id))
        )

    @api.model
    def _kuwait_create_commands(self):
        tier_commands = [
            (0, 0, {
                'sequence': (index + 1) * 10,
                'year_from': tier.year_from,
                'year_to': tier.year_to or 0,
                'open_ended': tier.year_to is None,
                'days_per_year': tier.days_per_year,
            })
            for index, tier in enumerate(kuwait_tiers())
        ]
        band_commands = [
            (0, 0, {
                'sequence': (index + 1) * 10,
                'from_years': band.from_years,
                'from_inclusive': band.from_inclusive,
                'to_years': band.to_years or 0,
                'to_inclusive': band.to_inclusive,
                'open_ended': band.to_years is None,
                'factor_numerator': band.numerator,
                'factor_denominator': band.denominator,
            })
            for index, band in enumerate(kuwait_bands())
        ]
        return tier_commands, band_commands


class GccIndemnityTier(models.Model):
    _name = 'gcc.indemnity.tier'
    _description = 'Indemnity Tenure Tier'
    _order = 'sequence, year_from, id'

    policy_id = fields.Many2one('gcc.indemnity.policy', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='policy_id.company_id', store=True, index=True)
    sequence = fields.Integer(default=10)
    year_from = fields.Integer(
        string='From service year',
        required=True,
        help='Zero-based index of the first service year in this tier. Year 0 is the first year of employment.',
    )
    year_to = fields.Integer(
        string='Until service year',
        help='Exclusive end, ignored when the tier is open-ended. A tier until year 5 covers the first five service years.',
    )
    open_ended = fields.Boolean(string='Open-ended')
    days_per_year = fields.Integer(string='Wage-days per year', required=True)

    @api.constrains('year_from', 'year_to', 'open_ended', 'days_per_year')
    def _check_tier(self):
        for tier in self:
            if tier.year_from < 0 or tier.days_per_year < 0:
                raise ValidationError(self.env._('Tenure tiers cannot use negative years or wage-days.'))
            if not tier.open_ended and tier.year_to <= tier.year_from:
                raise ValidationError(self.env._('A closed tier must end after the service year it starts on.'))


class GccIndemnityResignationBand(models.Model):
    _name = 'gcc.indemnity.resignation.band'
    _description = 'Indemnity Resignation Band'
    _order = 'sequence, from_years, id'

    policy_id = fields.Many2one('gcc.indemnity.policy', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='policy_id.company_id', store=True, index=True)
    sequence = fields.Integer(default=10)
    from_years = fields.Integer(string='From years', required=True)
    from_inclusive = fields.Boolean(string='From inclusive', default=True)
    to_years = fields.Integer(string='To years')
    to_inclusive = fields.Boolean(string='To inclusive')
    open_ended = fields.Boolean(string='Open-ended')
    factor_numerator = fields.Integer(string='Factor numerator', required=True, default=1)
    factor_denominator = fields.Integer(string='Factor denominator', required=True, default=1)

    @api.constrains('from_years', 'factor_numerator', 'factor_denominator')
    def _check_band(self):
        for band in self:
            if band.from_years < 0:
                raise ValidationError(self.env._('Resignation bands cannot start on a negative year.'))
            if band.factor_denominator <= 0 or band.factor_numerator < 0:
                raise ValidationError(self.env._('The resignation factor must be a non-negative fraction.'))
