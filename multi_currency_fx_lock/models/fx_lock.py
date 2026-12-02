# Part of Multi-currency FX Rate Lock. LGPL-3.0.

"""Shared rate lock for sales orders and purchase orders.

The locked rate uses Odoo's commercial convention: how many units of the
transaction currency equal one unit of the company currency. A rate of 0.900
on a USD company and a EUR order means 1 USD = 0.900 EUR. The company-currency
amount is the transaction amount divided by that rate.
"""

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools.float_utils import float_compare, float_is_zero, float_round

ALLOWED_TRANSACTION_CURRENCIES = ('USD', 'EUR', 'KWD', 'TRY')
RATE_DIGITS = 8
GUARDED_FIELDS = frozenset({
    'fx_transaction_currency_id',
    'fx_lock_rate',
    'fx_rate_locked',
})


class FxRateLockMixin(models.AbstractModel):
    _name = 'fx.rate.lock.mixin'
    _description = 'FX Rate Lock Mixin'

    fx_transaction_currency_id = fields.Many2one(
        'res.currency',
        string='Transaction Currency',
        domain="[('name', 'in', ('USD', 'EUR', 'KWD', 'TRY'))]",
        tracking=True,
        help='Original commercial currency. USD, EUR, KWD, and TRY are accepted. '
             'It must stay equal to the order currency while the rate is locked.',
    )
    fx_lock_rate = fields.Float(
        string='Locked FX Rate',
        digits=(16, RATE_DIGITS),
        tracking=True,
        help='Units of the transaction currency for one unit of the company currency. '
             'Example: company USD, transaction EUR, rate 0.90000000 means 1 USD = 0.900 EUR.',
    )
    fx_rate_locked = fields.Boolean(
        string='FX Rate Locked',
        tracking=True,
        help='When set, invoices and bills inherit this rate. Only Finance can lock or unlock it.',
    )

    @api.depends('company_id', 'company_id.currency_id')
    def _compute_fx_company_currency(self):
        for order in self:
            company = order.company_id
            order.fx_company_currency_id = company.currency_id if company else False

    @api.depends('amount_total', 'fx_lock_rate', 'fx_rate_locked', 'currency_rate', 'currency_id', 'company_id')
    def _compute_fx_amounts(self):
        for order in self:
            order.fx_transaction_amount = order.amount_total
            order.fx_company_amount = order._fx_to_company(order.amount_total, order._fx_effective_rate())

    def _fx_effective_rate(self):
        self.ensure_one()
        if self.fx_rate_locked and not self._fx_rate_is_zero(self.fx_lock_rate):
            return self.fx_lock_rate
        return self.currency_rate or 0.0

    def _fx_to_company(self, amount, rate):
        """Convert a transaction amount with half-up rounding in the company currency."""
        self.ensure_one()
        company_currency = self.company_id.currency_id or self.currency_id
        if company_currency and self._fx_rate_is_zero(rate):
            return 0.0
        rounding = company_currency.rounding if company_currency else 0.01
        return float_round((amount or 0.0) / rate, precision_rounding=rounding)

    @api.model
    def _fx_rate_is_zero(self, rate):
        return float_is_zero(rate or 0.0, precision_digits=RATE_DIGITS)

    @api.model
    def _fx_check_override_group(self):
        if self.env.su:
            return
        if not self.env.user.has_group('multi_currency_fx_lock.group_fx_rate_override'):
            raise AccessError(self.env._(
                'Only Finance users in FX Rate Lock and Override can lock, unlock, or change a commercial exchange rate.'
            ))

    @api.model_create_multi
    def create(self, vals_list):
        if any(GUARDED_FIELDS & set(vals) for vals in vals_list):
            self._fx_check_override_group()
        return super().create(vals_list)

    def write(self, vals):
        if GUARDED_FIELDS & set(vals):
            self._fx_check_override_group()
        orders = super().write(vals)
        if vals.get('fx_rate_locked'):
            for order in self:
                order.message_post(body=order._fx_lock_message())
        return orders

    @api.constrains('fx_lock_rate', 'fx_rate_locked', 'fx_transaction_currency_id', 'currency_id', 'company_id')
    def _check_fx_lock(self):
        for order in self:
            order._fx_validate_lock()

    def _fx_validate_lock(self):
        self.ensure_one()
        currency = self.fx_transaction_currency_id
        if currency and currency.name not in ALLOWED_TRANSACTION_CURRENCIES:
            raise ValidationError(self.env._(
                'Transaction currency must be USD, EUR, KWD, or TRY. %(code)s is not accepted.',
                code=currency.name,
            ))
        rate = self.fx_lock_rate or 0.0
        if float_compare(rate, 0.0, precision_digits=RATE_DIGITS) < 0:
            raise ValidationError(self.env._('The exchange rate must be greater than zero.'))
        if not self.fx_rate_locked:
            return
        if not currency:
            raise ValidationError(self.env._('Choose the transaction currency before locking the exchange rate.'))
        if self._fx_rate_is_zero(rate):
            raise ValidationError(self.env._('The exchange rate must be greater than zero.'))
        if self.currency_id != currency:
            raise ValidationError(self.env._(
                'Locked transaction currency %(locked)s must stay equal to the order currency %(order)s. '
                'The order currency was not changed.',
                locked=currency.name,
                order=self.currency_id.name or '',
            ))
        company_currency = self.company_id.currency_id
        if company_currency and currency == company_currency and float_compare(rate, 1.0, precision_digits=RATE_DIGITS) != 0:
            raise ValidationError(self.env._(
                'When the transaction currency is the company currency %(code)s, the locked rate must be 1.',
                code=company_currency.name,
            ))

    def _fx_lock_message(self):
        self.ensure_one()
        transaction = self.currency_id
        company = self.company_id.currency_id
        return self.env._(
            'FX rate locked.\n'
            'Transaction total: %(transaction_amount)s %(transaction)s\n'
            'Company equivalent: %(company_amount)s %(company)s\n'
            'Rate: 1 %(company)s = %(rate)s %(transaction)s',
            transaction_amount=self._fx_format_amount(self.fx_transaction_amount, transaction),
            company_amount=self._fx_format_amount(self.fx_company_amount, company),
            transaction=transaction.name or '',
            company=company.name or '',
            rate=f'{(self.fx_lock_rate or 0.0):.{RATE_DIGITS}f}',
        )

    @api.model
    def _fx_format_amount(self, amount, currency):
        digits = currency.decimal_places if currency else 2
        rounded = float_round(amount or 0.0, precision_digits=digits)
        return f'{rounded:.{digits}f}'

    def _fx_prepare_downstream_vals(self):
        """Values copied onto the invoice or bill. Currency is the order currency."""
        self.ensure_one()
        if not self.fx_rate_locked:
            return {}
        return {
            'currency_id': self.currency_id.id,
            'fx_transaction_currency_id': self.fx_transaction_currency_id.id,
            'fx_lock_rate': self.fx_lock_rate,
            'fx_rate_locked': True,
            'fx_source_document': self.name or '',
        }
