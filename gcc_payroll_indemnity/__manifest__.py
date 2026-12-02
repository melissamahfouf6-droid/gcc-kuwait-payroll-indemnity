{
    'name': 'GCC Payroll and End-of-Service Indemnity',
    'version': '19.0.1.0.0',
    'category': 'Human Resources',
    'summary': 'Kuwait end-of-service indemnity accrual, settlement, and WPS salary summary',
    'description': """
Kuwait and GCC end-of-service indemnity for Odoo 19.

Odoo 19 merged hr_contract into hr and replaced hr.contract with hr.version.
This module extends that contract record together with accounting: salary
structure, Article 51/53 indemnity, balanced journal entries, and a WPS-style
CSV protected by HR Officer, HR Manager, and employee record rules.
    """,
    'author': 'GCC Payroll',
    'license': 'LGPL-3',
    'depends': [
        'hr',
        'account',
        'base_iban',
        'mail',
    ],
    'data': [
        'security/ir.model.access.csv',
        'security/indemnity_security.xml',
        'data/currency_data.xml',
        'data/ir_sequence_data.xml',
        'views/hr_contract_views.xml',
        'views/indemnity_policy_views.xml',
        'views/indemnity_accrual_views.xml',
        'views/res_config_settings_views.xml',
        'wizards/accrual_wizard_views.xml',
        'wizards/settlement_wizard_views.xml',
        'wizards/wps_export_views.xml',
        'views/menus.xml',
    ],
    'post_init_hook': 'post_init_hook',
    'installable': True,
    'application': False,
}
