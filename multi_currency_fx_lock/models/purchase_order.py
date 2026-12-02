# Part of Multi-currency FX Rate Lock. LGPL-3.0.

from odoo import api, fields, models
from odoo.tools.float_utils import float_compare

from .fx_lock import RATE_DIGITS


class PurchaseOrder(models.Model):
    _name = 'purchase.order'
    _inherit = ['purchase.order', 'fx.rate.lock.mixin']

    fx_company_currency_id = fields.Many2one(
        'res.currency',
        string='FX Company Currency',
        compute='_compute_fx_company_currency',
    )
    fx_transaction_amount = fields.Monetary(
        string='Transaction Total',
        currency_field='currency_id',
        compute='_compute_fx_amounts',
    )
    fx_company_amount = fields.Monetary(
        string='Company-Currency Equivalent',
        currency_field='fx_company_currency_id',
        compute='_compute_fx_amounts',
        help='Transaction total divided by the locked rate, or by the market rate when the order is unlocked.',
    )

    @api.depends('currency_id', 'date_order', 'company_id', 'fx_rate_locked', 'fx_lock_rate')
    def _compute_currency_rate(self):
        locked = self.filtered(
            lambda order: order.fx_rate_locked and float_compare(order.fx_lock_rate, 0.0, precision_digits=RATE_DIGITS) > 0
        )
        for order in locked:
            order.currency_rate = order.fx_lock_rate
        super(PurchaseOrder, self - locked)._compute_currency_rate()

    def _prepare_invoice(self):
        values = super()._prepare_invoice()
        values.update(self._fx_prepare_downstream_vals())
        return values

    def action_create_invoice(self, attachment_ids=False):
        orders = self.with_context(fx_lock_propagation=True)
        return super(PurchaseOrder, orders).action_create_invoice(attachment_ids=attachment_ids)
