# Part of Multi-currency FX Rate Lock. LGPL-3.0.

from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Command
from odoo.tests import TransactionCase, tagged
from odoo.tools.float_utils import float_compare, float_is_zero


@tagged('post_install', '-at_install')
class TestFxRateLock(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        for code in ('USD', 'EUR', 'KWD', 'TRY', 'GBP'):
            currency = cls.env.ref(f'base.{code}')
            currency.active = True
        if not cls.env['account.account'].with_company(cls.company).search_count([]):
            cls.env['account.chart.template'].try_loading('generic_coa', cls.company, install_demo=False)
        cls.company_currency = cls.company.currency_id
        cls.eur = cls.env.ref('base.EUR')
        cls.kwd = cls.env.ref('base.KWD')
        cls.gbp = cls.env.ref('base.GBP')
        cls.product = cls.env['product.product'].create({
            'name': 'FX Advisory',
            'type': 'service',
            'invoice_policy': 'order',
            'list_price': 90.0,
            'purchase_ok': True,
            'taxes_id': [Command.clear()],
            'supplier_taxes_id': [Command.clear()],
        })
        cls.pricelist = cls.env['product.pricelist'].create({
            'name': 'EUR transactions',
            'currency_id': cls.eur.id,
            'company_id': cls.company.id,
        })
        cls.customer = cls.env['res.partner'].create({'name': 'Northwind Trading'})
        cls.vendor = cls.env['res.partner'].create({
            'name': 'Gulf Supplies',
            'property_purchase_currency_id': cls.kwd.id,
        })
        cls.sales_user = cls.env['res.users'].create({
            'name': 'Lina Sales',
            'login': 'lina.sales.fx.lock',
            'email': 'lina.sales.fx.lock@example.com',
            'company_id': cls.company.id,
            'company_ids': [Command.set(cls.company.ids)],
            'group_ids': [Command.set([cls.env.ref('sales_team.group_sale_salesman_all_leads').id])],
        })
        cls.invoice_user = cls.env['res.users'].create({
            'name': 'Omar Invoicing',
            'login': 'omar.invoicing.fx.lock',
            'email': 'omar.invoicing.fx.lock@example.com',
            'company_id': cls.company.id,
            'company_ids': [Command.set(cls.company.ids)],
            'group_ids': [Command.set([cls.env.ref('account.group_account_invoice').id])],
        })

    def _same(self, amount, expected, currency):
        self.assertEqual(
            float_compare(amount, expected, precision_rounding=currency.rounding),
            0,
            f'{amount} != {expected} {currency.name}',
        )

    def _sale_order(self):
        return self.env['sale.order'].create({
            'partner_id': self.customer.id,
            'pricelist_id': self.pricelist.id,
            'order_line': [Command.create({
                'product_id': self.product.id,
                'product_uom_qty': 1,
                'price_unit': 90.0,
            })],
        })

    def _lock_sale(self, order, rate=0.9):
        order.write({
            'fx_transaction_currency_id': self.eur.id,
            'fx_lock_rate': rate,
            'fx_rate_locked': True,
        })
        return order

    def test_zero_and_negative_rates_are_rejected(self):
        order = self._sale_order()
        with self.assertRaises(ValidationError):
            order.write({'fx_lock_rate': -1.0})
        with self.assertRaises(ValidationError):
            order.write({
                'fx_transaction_currency_id': self.eur.id,
                'fx_lock_rate': 0.0,
                'fx_rate_locked': True,
            })
        self.assertFalse(order.fx_rate_locked)
        self.assertEqual(order.currency_id, self.eur)

    def test_transaction_currency_must_stay_on_the_order(self):
        order = self._sale_order()
        original = order.currency_id
        with self.assertRaises(ValidationError):
            order.write({'fx_transaction_currency_id': self.gbp.id})
        with self.assertRaises(ValidationError):
            order.write({
                'fx_transaction_currency_id': self.kwd.id,
                'fx_lock_rate': 0.3,
                'fx_rate_locked': True,
            })
        self.assertEqual(order.currency_id, original)
        self.assertEqual(original.name, 'EUR')

    def test_company_amount_uses_half_up_rounding(self):
        order = self._sale_order()
        rounded = order._fx_to_company(10.0, 3.0)
        if self.company_currency.decimal_places >= 3:
            self.assertEqual(rounded, 3.333)
        else:
            self.assertEqual(rounded, 3.33)

    def test_sale_lock_propagates_to_the_invoice(self):
        order = self._lock_sale(self._sale_order())
        self.assertEqual(order.currency_id.name, 'EUR')
        self._same(order.fx_transaction_amount, 90.0, self.eur)
        self._same(order.fx_company_amount, 100.0, self.company_currency)
        self.assertEqual(
            float_compare(order.currency_rate, 0.9, precision_digits=8),
            0,
        )
        order.action_confirm()
        invoice = order._create_invoices()
        self.assertEqual(invoice.currency_id, self.eur)
        self.assertEqual(invoice.fx_transaction_currency_id, self.eur)
        self.assertTrue(invoice.fx_rate_locked)
        self.assertEqual(float_compare(invoice.invoice_currency_rate, 0.9, precision_digits=8), 0)
        self.assertEqual(float_compare(invoice.fx_lock_rate, 0.9, precision_digits=8), 0)
        self._same(invoice.amount_total, 90.0, self.eur)
        self._same(invoice.fx_company_amount, 100.0, self.company_currency)
        self.assertTrue(any('EUR' in (message.body or '') and '0.90000000' in (message.body or '') for message in invoice.message_ids))

    def test_purchase_lock_propagates_to_the_bill(self):
        order = self.env['purchase.order'].create({
            'partner_id': self.vendor.id,
            'currency_id': self.kwd.id,
            'order_line': [Command.create({
                'product_id': self.product.id,
                'name': 'FX Advisory',
                'product_qty': 1,
                'price_unit': 30.0,
                'date_planned': '2026-12-02',
            })],
        })
        self.assertEqual(order.currency_id, self.kwd)
        order.write({
            'fx_transaction_currency_id': self.kwd.id,
            'fx_lock_rate': 0.3,
            'fx_rate_locked': True,
        })
        self._same(order.fx_transaction_amount, 30.0, self.kwd)
        self._same(order.fx_company_amount, 100.0, self.company_currency)
        order.button_confirm()
        order.action_create_invoice()
        bill = order.invoice_ids
        self.assertEqual(len(bill), 1)
        self.assertEqual(bill.currency_id, self.kwd)
        self.assertEqual(bill.move_type, 'in_invoice')
        self.assertTrue(bill.fx_rate_locked)
        self.assertEqual(float_compare(bill.invoice_currency_rate, 0.3, precision_digits=8), 0)
        self._same(bill.amount_total, 30.0, self.kwd)
        self._same(bill.fx_company_amount, 100.0, self.company_currency)

    def test_settlement_variance_and_adjustment_hook(self):
        order = self._lock_sale(self._sale_order())
        order.action_confirm()
        invoice = order._create_invoices()
        invoice.fx_settlement_rate = 1.0
        self.assertEqual(invoice.fx_variance_kind, 'realized')
        self._same(invoice.fx_company_amount, 100.0, self.company_currency)
        self._same(invoice.fx_comparison_amount, 90.0, self.company_currency)
        self._same(invoice.fx_variance_amount, 10.0, self.company_currency)
        payload = invoice._prepare_fx_adjustment_move()
        self.assertEqual(len(payload['line_ids']), 2)
        self.assertTrue(float_is_zero(
            sum(line['debit'] - line['credit'] for line in payload['line_ids']),
            precision_rounding=self.company_currency.rounding,
        ))
        self.assertTrue(all(line['currency_id'] == self.company_currency.id for line in payload['line_ids']))
        invoice.action_log_fx_variance()
        self.assertIn('EUR', invoice.fx_variance_log)
        self.assertIn(self.company_currency.name, invoice.fx_variance_log)
        self.assertTrue(any('realized' in (message.body or '').lower() or 'Realized' in (message.body or '') for message in invoice.message_ids))

    def test_sales_user_cannot_unlock_and_invoicing_user_cannot_override(self):
        order = self._lock_sale(self._sale_order())
        order.user_id = self.sales_user
        with self.assertRaises(AccessError):
            order.with_user(self.sales_user).write({'fx_rate_locked': False})
        with self.assertRaises(AccessError):
            order.with_user(self.sales_user).write({'fx_lock_rate': 1.1})
        self.assertTrue(order.fx_rate_locked)
        self.assertEqual(float_compare(order.fx_lock_rate, 0.9, precision_digits=8), 0)

        order.action_confirm()
        invoice = order._create_invoices()
        with self.assertRaises(AccessError):
            invoice.with_user(self.invoice_user).write({
                'fx_rate_overridden': True,
                'fx_override_rate': 1.0,
            })
        with self.assertRaises(AccessError):
            invoice.with_user(self.invoice_user).write({'invoice_currency_rate': 1.0})
        self.assertFalse(invoice.fx_rate_overridden)
        self.assertEqual(invoice.currency_id, self.eur)
        self.assertEqual(float_compare(invoice.invoice_currency_rate, 0.9, precision_digits=8), 0)

        invoice.write({'fx_rate_overridden': True, 'fx_override_rate': 1.0})
        self.assertEqual(float_compare(invoice.invoice_currency_rate, 1.0, precision_digits=8), 0)
        self.assertEqual(float_compare(invoice.fx_lock_rate, 0.9, precision_digits=8), 0)
        self.assertEqual(invoice.currency_id.name, 'EUR')
