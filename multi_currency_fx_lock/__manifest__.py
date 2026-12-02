{
    'name': 'Multi-currency FX Rate Lock',
    'version': '19.0.1.0.0',
    'category': 'Accounting/Accounting',
    'summary': 'Lock commercial exchange rates on sales orders, purchase orders, invoices, and bills',
    'description': """
Lock the exchange rate and the original transaction currency on sales and
purchase orders. Invoices and vendor bills inherit that rate. Only the Finance
FX role can unlock it or book a different rate. Company-currency equivalents
are stored beside the transaction amount, and FX variance can be logged or
prepared as a balanced adjustment entry.
    """,
    'author': 'Melissa Mahfouf',
    'license': 'LGPL-3',
    'depends': [
        'sale',
        'purchase',
        'account',
        'mail',
    ],
    'data': [
        'security/fx_security.xml',
        'views/sale_order_views.xml',
        'views/purchase_order_views.xml',
        'views/account_move_views.xml',
    ],
    'installable': True,
    'application': False,
}
