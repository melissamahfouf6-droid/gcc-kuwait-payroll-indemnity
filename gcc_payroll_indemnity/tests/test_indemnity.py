# Part of GCC Payroll Indemnity. LGPL-3.0.

import base64
from datetime import date

import psycopg2

from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Command
from odoo.tests import TransactionCase, tagged
from odoo.tools.float_utils import float_compare, float_is_zero

from odoo.addons.gcc_payroll_indemnity.services.indemnity_calculator import (
    SEPARATION_DISMISSAL,
    SEPARATION_RESIGNATION,
    SEPARATION_TERMINATION,
    IndemnityInput,
    compute_indemnity,
    kuwait_bands,
    kuwait_tiers,
)


def _input(start, end, monthly, separation, digits=3):
    return IndemnityInput(
        accrual_start=start,
        as_of=end,
        monthly_remuneration=monthly,
        precision_digits=digits,
        day_basis=30,
        cap_months=18.0,
        tiers=kuwait_tiers(),
        separation=separation,
        bands=kuwait_bands(),
        currency_name='KWD',
    )


@tagged('post_install', '-at_install')
class TestIndemnityCalculator(TransactionCase):
    """Tenure edges from Kuwait Law 6/2010, Articles 51 and 53.

    Amounts are fils (three decimal places). A contract starting on 1 January
    2020 reaches exactly five years on 31 December 2024.
    """

    def test_exact_five_years_termination_is_half_a_month_per_year(self):
        result = compute_indemnity(_input(date(2020, 1, 1), date(2024, 12, 31), 300.0, SEPARATION_TERMINATION))
        self.assertEqual(result.completed_years, 5)
        self.assertEqual(result.extra_days, 0)
        self.assertEqual(result.service_days, 1827)
        self.assertFalse(result.cap_applied)
        self.assertEqual(result.factor_numerator, 1)
        self.assertTrue(float_is_zero(result.entitled_amount - 750.0, precision_digits=3))

    def test_day_after_five_years_uses_the_second_tier(self):
        result = compute_indemnity(_input(date(2020, 1, 1), date(2025, 1, 1), 300.0, SEPARATION_TERMINATION))
        self.assertEqual((result.completed_years, result.extra_days), (5, 1))
        self.assertTrue(float_is_zero(result.entitled_amount - 750.822, precision_digits=3))

    def test_one_day_of_service_rounds_half_up(self):
        result = compute_indemnity(_input(date(2020, 1, 1), date(2020, 1, 1), 100.0, SEPARATION_TERMINATION))
        self.assertEqual(result.service_days, 1)
        self.assertEqual(len(result.slices), 1)
        self.assertTrue(float_is_zero(result.entitled_amount - 0.137, precision_digits=3))

    def test_resignation_boundaries(self):
        start = date(2017, 1, 1)
        before_three = compute_indemnity(_input(start, date(2019, 12, 30), 100.0, SEPARATION_RESIGNATION))
        exact_three = compute_indemnity(_input(start, date(2019, 12, 31), 100.0, SEPARATION_RESIGNATION))
        exact_five = compute_indemnity(_input(date(2020, 1, 1), date(2024, 12, 31), 300.0, SEPARATION_RESIGNATION))
        after_five = compute_indemnity(_input(date(2020, 1, 1), date(2025, 1, 1), 300.0, SEPARATION_RESIGNATION))
        before_ten = compute_indemnity(_input(date(2020, 1, 1), date(2029, 12, 30), 300.0, SEPARATION_RESIGNATION))
        exact_ten = compute_indemnity(_input(date(2020, 1, 1), date(2029, 12, 31), 300.0, SEPARATION_RESIGNATION))

        self.assertEqual(before_three.factor_numerator, 0)
        self.assertTrue(float_is_zero(before_three.entitled_amount, precision_digits=3))
        self.assertEqual((exact_three.factor_numerator, exact_three.factor_denominator), (1, 2))
        self.assertTrue(float_is_zero(exact_three.entitled_amount - 75.0, precision_digits=3))
        self.assertEqual((exact_five.factor_numerator, exact_five.factor_denominator), (1, 2))
        self.assertTrue(float_is_zero(exact_five.entitled_amount - 375.0, precision_digits=3))
        self.assertEqual((after_five.factor_numerator, after_five.factor_denominator), (2, 3))
        self.assertTrue(float_is_zero(after_five.entitled_amount - 500.548, precision_digits=3))
        self.assertEqual(before_ten.completed_years, 9)
        self.assertEqual((before_ten.factor_numerator, before_ten.factor_denominator), (2, 3))
        self.assertEqual((exact_ten.factor_numerator, exact_ten.factor_denominator), (1, 1))
        self.assertTrue(float_is_zero(exact_ten.entitled_amount - 2250.0, precision_digits=3))

    def test_forty_years_is_capped_at_eighteen_months(self):
        result = compute_indemnity(_input(date(2020, 1, 1), date(2059, 12, 31), 100.0, SEPARATION_TERMINATION))
        self.assertEqual(result.completed_years, 40)
        self.assertTrue(result.cap_applied)
        self.assertTrue(float_is_zero(result.uncapped_amount - 3750.0, precision_digits=3))
        self.assertTrue(float_is_zero(result.entitled_amount - 1800.0, precision_digits=3))

    def test_dismissal_for_cause_pays_nothing(self):
        result = compute_indemnity(_input(date(2020, 1, 1), date(2024, 12, 31), 300.0, SEPARATION_DISMISSAL))
        self.assertEqual(result.factor_numerator, 0)
        self.assertTrue(float_is_zero(result.entitled_amount, precision_digits=3))
        self.assertTrue(float_compare(result.gross_amount, 750.0, precision_digits=3) == 0)

    def test_negative_remuneration_and_inverted_dates_are_rejected(self):
        with self.assertRaises(ValueError):
            compute_indemnity(_input(date(2020, 1, 1), date(2024, 12, 31), -1.0, SEPARATION_TERMINATION))
        with self.assertRaises(ValueError):
            compute_indemnity(_input(date(2020, 1, 2), date(2020, 1, 1), 100.0, SEPARATION_TERMINATION))


@tagged('post_install', '-at_install')
class TestIndemnityEngine(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        kwd = cls.env.ref('base.KWD')
        kwd.active = True
        if not cls.env['account.account'].sudo().search_count([]) and not cls.env['account.move'].sudo().search_count([]):
            try:
                cls.company.currency_id = kwd
            except (ValidationError, ValueError):
                pass
        if not cls.company.country_id:
            cls.company.country_id = cls.env.ref('base.kw')
        if not cls.env['account.account'].with_company(cls.company).search_count([]):
            cls.env['account.chart.template'].try_loading('generic_coa', cls.company, install_demo=False)
        cls.salary_currency = cls.company.currency_id
        if cls.salary_currency.name not in ('KWD', 'USD', 'EUR'):
            raise AssertionError(f'Company currency {cls.salary_currency.name} is outside the payroll currencies.')
        cls._configure_accounts()
        cls.company._gcc_ensure_indemnity_policy()

    @classmethod
    def _configure_accounts(cls):
        Account = cls.env['account.account'].with_company(cls.company)
        expense = Account.search([('code', '=', '6300')], limit=1) or Account.search([
            ('account_type', '=', 'expense'),
        ], limit=1)
        payout = Account.search([('code', '=', '2300')], limit=1) or Account.search([
            ('account_type', '=', 'liability_payable'),
        ], limit=1)
        provision = Account.search([('code', '=', '2400')], limit=1)
        if not provision:
            provision = Account.create({
                'name': 'EOSB Provision',
                'code': '2400',
                'account_type': 'liability_current',
                'company_ids': [Command.set(cls.company.ids)],
            })
        journal = cls.env['account.journal'].search([
            ('code', '=', 'EOSB'),
            ('company_id', '=', cls.company.id),
        ], limit=1)
        if not journal:
            journal = cls.env['account.journal'].create({
                'name': 'End of Service',
                'code': 'EOSB',
                'type': 'general',
                'company_id': cls.company.id,
            })
        cls.company.write({
            'gcc_indemnity_journal_id': journal.id,
            'gcc_indemnity_expense_account_id': expense.id,
            'gcc_indemnity_provision_account_id': provision.id,
            'gcc_indemnity_payout_account_id': payout.id,
        })
        cls.expense_account = expense
        cls.provision_account = provision
        cls.payout_account = payout

    def _digits(self):
        return self.salary_currency.decimal_places

    def _same_money(self, amount, expected):
        self.assertEqual(
            float_compare(amount, expected, precision_digits=self._digits()),
            0,
            f'{amount} != {expected}',
        )

    def _employee(self, name, start, basic, **extra):
        values = {
            'name': name,
            'company_id': self.company.id,
            'contract_date_start': start,
            'gcc_accrual_start_date': start,
            'gcc_basic_salary': basic,
            'gcc_salary_currency_id': self.salary_currency.id,
            'gcc_indemnity_eligible': True,
        }
        values.update(extra)
        return self.env['hr.employee'].create(values)

    def _accrue(self, employee, start, end):
        return self.env['gcc.indemnity.accrual'].accrue_month(employee, start, end)

    def test_contract_rejects_negative_amounts_and_invalid_dates(self):
        with self.assertRaises(ValidationError):
            self._employee('Negative Salary', date(2020, 1, 1), -10.0)
        with self.assertRaises(ValidationError):
            self._employee(
                'Accrual Before Contract',
                date(2020, 1, 1),
                100.0,
                gcc_accrual_start_date=date(2019, 12, 31),
            )
        with self.assertRaises(ValidationError):
            self._employee(
                'Accrual After Contract',
                date(2020, 1, 1),
                100.0,
                contract_date_end=date(2020, 12, 31),
                gcc_accrual_start_date=date(2021, 1, 1),
            )
        with self.assertRaises(ValidationError):
            self._employee(
                'Deductions Too High',
                date(2020, 1, 1),
                10.0,
                gcc_other_deductions=11.0,
            )
        gbp = self.env.ref('base.GBP')
        gbp.active = True
        with self.assertRaises(ValidationError):
            self._employee('Sterling', date(2020, 1, 1), 10.0, gcc_salary_currency_id=gbp.id)
        usd = self.env.ref('base.USD')
        usd.active = True
        employee = self._employee('Dollar Contract', date(2020, 1, 1), 10.0, gcc_salary_currency_id=usd.id)
        self.assertEqual(employee.gcc_salary_currency_id, usd)

    def test_monthly_accrual_posts_a_balanced_entry_and_an_audit_note(self):
        employee = self._employee('Noura Al-Mutairi', date(2020, 1, 1), 300.0)
        accrual = self._accrue(employee, date(2020, 1, 1), date(2024, 12, 31))
        self.assertEqual(accrual.state, 'posted')
        self._same_money(accrual.entitled_amount, 750.0)
        self._same_money(accrual.expense_amount, 750.0)
        move = accrual.sudo().move_id
        self.assertEqual(move.state, 'posted')
        self.assertTrue(float_is_zero(sum(move.line_ids.mapped('balance')), precision_rounding=self.company.currency_id.rounding))
        self.assertEqual(move.line_ids.filtered(lambda line: line.debit).account_id, self.expense_account)
        self.assertEqual(move.line_ids.filtered(lambda line: line.credit).account_id, self.provision_account)
        self.assertTrue(any('Article 51' in (message.body or '') for message in accrual.message_ids))
        self.assertTrue(any('Article 51' in (message.body or '') for message in move.message_ids))

    def test_salary_increase_catches_up_the_whole_liability(self):
        employee = self._employee('Hassan Al-Kandari', date(2019, 1, 1), 100.0)
        first = self._accrue(employee, date(2019, 1, 1), date(2019, 12, 31))
        self._same_money(first.expense_amount, 50.0)
        employee.gcc_basic_salary = 200.0
        second = self._accrue(employee, date(2020, 1, 1), date(2020, 12, 31))
        self._same_money(second.entitled_amount, 200.0)
        self._same_money(second.book_provision, 50.0)
        self._same_money(second.expense_amount, 150.0)

    def test_cap_is_applied_when_the_run_is_posted(self):
        employee = self._employee('Laila Al-Sabah', date(2020, 1, 1), 100.0)
        accrual = self._accrue(employee, date(2020, 1, 1), date(2059, 12, 31))
        self.assertTrue(accrual.cap_applied)
        self._same_money(accrual.entitled_amount, 1800.0)

    def test_duplicate_and_overlapping_periods_are_rejected_until_cancel(self):
        employee = self._employee('Yousef Al-Rashid', date(2020, 1, 1), 300.0)
        first = self._accrue(employee, date(2020, 1, 1), date(2020, 1, 31))
        with self.assertRaises(ValidationError):
            self._accrue(employee, date(2020, 1, 1), date(2020, 1, 31))
        with self.assertRaises(ValidationError):
            self._accrue(employee, date(2020, 1, 15), date(2020, 2, 29))
        first.action_cancel()
        self.assertEqual(first.state, 'cancelled')
        self.assertTrue(first.sudo().reversal_move_id)
        rerun = self._accrue(employee, date(2020, 1, 1), date(2020, 1, 31))
        self.assertEqual(rerun.state, 'posted')
        self.assertEqual(
            self.env['gcc.indemnity.accrual'].search_count([
                ('employee_id', '=', employee.id),
                ('state', '!=', 'cancelled'),
            ]),
            1,
        )

    def test_sql_unique_index_rejects_a_copied_period(self):
        employee = self._employee('Index Guard', date(2020, 1, 1), 100.0)
        accrual = self._accrue(employee, date(2020, 3, 1), date(2020, 3, 31))
        self.env.cr.execute(
            """
            SELECT indexdef
              FROM pg_indexes
             WHERE tablename = 'gcc_indemnity_accrual'
            """
        )
        definitions = [
            row[0] for row in self.env.cr.fetchall()
            if 'unique' in row[0].lower() and 'period_start' in row[0]
        ]
        self.assertTrue(definitions)
        self.assertTrue(any('cancelled' in definition for definition in definitions))
        self.env.cr.execute(
            """
            SELECT column_name
              FROM information_schema.columns
             WHERE table_name = 'gcc_indemnity_accrual'
               AND column_name <> 'id'
             ORDER BY ordinal_position
            """
        )
        columns = [row[0] for row in self.env.cr.fetchall()]
        quoted = ', '.join(f'"{column}"' for column in columns)
        selected = ', '.join(
            "'SQL-DUP'" if column == 'name' else f'"{column}"'
            for column in columns
        )
        with self.assertRaises(psycopg2.Error), self.env.cr.savepoint():
            self.env.cr.execute(
                f'INSERT INTO gcc_indemnity_accrual ({quoted}) '
                f'SELECT {selected} FROM gcc_indemnity_accrual WHERE id = %s',
                (accrual.id,),
            )

    def test_zero_movement_posts_without_a_journal_entry(self):
        employee = self._employee('Zero Wage', date(2020, 1, 1), 0.0)
        accrual = self._accrue(employee, date(2020, 1, 1), date(2020, 1, 31))
        self.assertEqual(accrual.state, 'posted')
        self.assertFalse(accrual.sudo().move_id)
        with self.assertRaises(ValidationError):
            self._accrue(employee, date(2020, 1, 1), date(2020, 1, 31))

    def test_resignation_settlement_pays_half_and_releases_the_provision(self):
        employee = self._employee('Mariam Al-Awadhi', date(2020, 1, 1), 300.0)
        self._accrue(employee, date(2020, 1, 1), date(2024, 12, 31))
        settlement = self.env['gcc.indemnity.accrual'].settle(
            employee, date(2024, 12, 31), 'resignation',
        )
        self._same_money(settlement.entitled_amount, 375.0)
        self._same_money(settlement.book_provision, 750.0)
        self._same_money(settlement.payout_amount, 375.0)
        self._same_money(settlement.expense_amount, -375.0)
        move = settlement.sudo().move_id
        self.assertTrue(float_is_zero(sum(move.line_ids.mapped('balance')), precision_rounding=self.company.currency_id.rounding))
        self._same_money(
            sum(move.line_ids.filtered(lambda line: line.account_id == self.provision_account).mapped('debit')),
            750.0,
        )
        self._same_money(
            sum(move.line_ids.filtered(lambda line: line.account_id == self.payout_account).mapped('credit')),
            375.0,
        )
        self._same_money(
            sum(move.line_ids.filtered(lambda line: line.account_id == self.expense_account).mapped('credit')),
            375.0,
        )
        with self.assertRaises(ValidationError):
            self.env['gcc.indemnity.accrual'].settle(employee, date(2024, 12, 31), 'termination')

    def test_dismissal_releases_the_provision_without_a_payout(self):
        employee = self._employee('Faisal Al-Enezi', date(2020, 1, 1), 300.0)
        self._accrue(employee, date(2020, 1, 1), date(2024, 12, 31))
        settlement = self.env['gcc.indemnity.accrual'].settle(
            employee, date(2024, 12, 31), 'dismissal_for_cause',
        )
        self.assertTrue(float_is_zero(settlement.payout_amount, precision_digits=self._digits()))
        self._same_money(settlement.expense_amount, -750.0)
        move = settlement.sudo().move_id
        payout_lines = move.line_ids.filtered(lambda line: line.account_id == self.payout_account)
        self.assertFalse(payout_lines)
        self.assertTrue(float_is_zero(sum(move.line_ids.mapped('balance')), precision_rounding=self.company.currency_id.rounding))

    def test_employee_cannot_read_another_accrual_or_export_wps(self):
        owner_user = self.env['res.users'].create({
            'name': 'Dana Employee',
            'login': 'dana.employee.indemnity',
            'email': 'dana.employee.indemnity@example.com',
            'company_id': self.company.id,
            'company_ids': [Command.set(self.company.ids)],
            'group_ids': [Command.set([self.env.ref('base.group_user').id])],
        })
        officer = self.env['res.users'].create({
            'name': 'Huda Officer',
            'login': 'huda.officer.indemnity',
            'email': 'huda.officer.indemnity@example.com',
            'company_id': self.company.id,
            'company_ids': [Command.set(self.company.ids)],
            'group_ids': [Command.set([self.env.ref('hr.group_hr_user').id])],
        })
        owner = self._employee('Dana Employee', date(2020, 1, 1), 100.0)
        colleague = self._employee('Sara Colleague', date(2020, 1, 1), 100.0)
        owner.user_id = owner_user
        own_run = self._accrue(owner, date(2020, 1, 1), date(2020, 1, 31))
        other_run = self._accrue(colleague, date(2020, 1, 1), date(2020, 1, 31))

        self.assertEqual(own_run.with_user(owner_user).read(['name'])[0]['name'], own_run.name)
        visible = self.env['gcc.indemnity.accrual'].with_user(owner_user).search([])
        self.assertEqual(visible, own_run)
        with self.assertRaises(AccessError):
            other_run.with_user(owner_user).read(['name'])
        with self.assertRaises(AccessError):
            self.env['gcc.wps.export.wizard'].with_user(owner_user).create({
                'period_start': date(2020, 1, 1),
                'period_end': date(2020, 1, 31),
            })
        with self.assertRaises(AccessError):
            self.env['gcc.wps.export.wizard'].with_user(officer).create({
                'period_start': date(2020, 1, 1),
                'period_end': date(2020, 1, 31),
            })
        with self.assertRaises(AccessError):
            own_run.with_user(officer).write({'calculation_breakdown': 'tampered'})
        with self.assertRaises(AccessError):
            own_run.with_user(officer).action_post()

    def test_wps_export_includes_net_pay_and_iban(self):
        employee = self._employee(
            'Amal Al-Shammari',
            date(2020, 1, 1),
            250.0,
            gcc_housing_allowance=40.0,
            gcc_transport_allowance=10.0,
            gcc_other_deductions=5.0,
            identification_id='290010112345',
        )
        bank = self.env['res.partner.bank'].create({
            'acc_number': 'KW81CBKU0000000000001234560101',
            'partner_id': employee.work_contact_id.id,
            'allow_out_payment': True,
        })
        employee.bank_account_ids = [Command.link(bank.id)]
        self._accrue(employee, date(2020, 1, 1), date(2020, 1, 31))
        wizard = self.env['gcc.wps.export.wizard'].create({
            'company_id': self.company.id,
            'period_start': date(2020, 1, 1),
            'period_end': date(2020, 1, 31),
            'employee_ids': [Command.set(employee.ids)],
        })
        wizard.action_export()
        content = base64.b64decode(wizard.file_data).decode('utf-8-sig')
        self.assertIn('Amal Al-Shammari', content)
        self.assertIn('KW81CBKU0000000000001234560101', content)
        self.assertIn('290010112345', content)
        self.assertIn(f'{295:.{self._digits()}f}', content)
        self.assertIn('OK', content)
