# Part of GCC Payroll Indemnity. LGPL-3.0.


def post_init_hook(env):
    """Activate the salary currencies and seed the Kuwait schedule on existing companies."""
    currencies = env['res.currency'].with_context(active_test=False).search([
        ('name', 'in', ('KWD', 'USD', 'EUR')),
    ])
    currencies.write({'active': True})
    env['res.company'].search([])._gcc_ensure_indemnity_policy()
