# Odoo 19 GCC payroll and FX rate lock

Two installable addons:

- `multi_currency_fx_lock` locks the commercial exchange rate on sales orders, purchase orders, invoices, and bills.
- `gcc_payroll_indemnity` accrues Kuwait end-of-service indemnity and exports a WPS-style pay file.

## Multi-currency FX rate lock

`multi_currency_fx_lock` extends `sale`, `purchase`, and `account`. Finance locks the rate that was agreed on the contract. Downstream invoices and vendor bills keep that rate and the original transaction currency (`USD`, `EUR`, `KWD`, or `TRY`). A later market rate does not replace either one unless a user in **FX Rate Lock and Override** (`group_fx_rate_override`) records an override.

### Rate convention

The locked rate follows Odoo's commercial rate: how many units of the transaction currency equal one unit of the company currency.

`1 company currency = fx_lock_rate transaction currency`

A USD company and a EUR order locked at `0.90000000` means `1 USD = 0.900 EUR`. The company-currency equivalent is the transaction total divided by that rate, rounded half-up with the company currency's rounding (`float_round`). Comparisons use `float_compare` and `float_is_zero`. The transaction total stays on `amount_total` in the order currency. `fx_company_amount` is the converted figure and does not rewrite `currency_id`.

### Accounting data flow

1. A Finance user sets the transaction currency and the locked rate on the sales order or purchase order and turns on **FX Rate Locked**. The order's stored `currency_rate` becomes the locked rate, so company-currency totals use it. The order currency must already be the locked currency. The module does not swap the currency code to force a match.
2. Confirming the order and creating the invoice or bill copies the currency, the locked rate, and the source document number. Creation runs with `fx_lock_propagation`, so the copy is allowed for the user who is invoicing the order. The invoice chatter records both amounts and both currency codes.
3. While the invoice is locked and not overridden, `invoice_currency_rate` is the locked rate. That is the rate Odoo uses to value the receivable or payable in company currency. Resetting the rate from the currency widget is an override and requires the Finance group.
4. Variance is the locked company-currency amount minus the amount at the comparison rate. With no settlement rate, the comparison is the valuation rate on the invoice date and the variance is unrealized. A settlement rate makes it realized.
5. `account.move._prepare_fx_adjustment_move()` is the extension hook. It returns a balanced company-currency entry: a positive variance debits the exchange-loss account and credits the receivable or payable; a negative variance does the opposite. `action_log_fx_variance` stores that breakdown and posts it on the chatter. `action_create_fx_adjustment` creates the draft entry when the company exchange journal and gain/loss accounts are set.

### Server-side rules

| Rule | What happens |
| --- | --- |
| Rate &lt; 0, or a locked rate of 0 | `ValidationError` |
| Transaction currency outside USD, EUR, KWD, TRY | `ValidationError` |
| Locked currency different from the document currency | `ValidationError`. The document currency is left as it was |
| Same currency as the company, locked rate other than 1 | `ValidationError` |
| Lock, unlock, or edit the rate without `group_fx_rate_override` | `AccessError` |
| Override the invoice rate, settlement rate, or reset the currency widget without that group | `AccessError` |

`sale.order`, `purchase.order`, and `account.move` already track chatter. The rate, the lock, the override, and the settlement rate use `tracking=True`, and lock, propagation, override, and variance actions post an explicit note.

Administrators (`base.user_root` and `base.user_admin`) are in the Finance group so a fresh database can lock a rate. Other users need the group assigned.

## GCC / Kuwait payroll and end-of-service indemnity

`gcc_payroll_indemnity` extends the employee contract and accounting so a Kuwait company can configure salary, accrue end-of-service indemnity, post the provision, settle it, and export a WPS-style pay file.

Odoo 19 merged the `hr_contract` module into `hr` and replaced `hr.contract` with `hr.version`. `hr.employee` inherits that version, so the salary fields on the employee Payroll tab are the contract. Depending on the removed `hr_contract` module would stop the addon from installing.

## What you can do

1. Open an employee, Payroll tab, and enter basic salary, housing, transport, deductions, currency (`KWD`, `USD`, or `EUR`), and the indemnity accrual start. Amounts cannot be negative, deductions cannot exceed gross pay, and the accrual start has to sit inside the contract dates.
2. Review **Employees → Configuration → Indemnity Policies**. A new company receives the Kuwait Law 6/2010 schedule. Tiers and resignation bands are editable.
3. Set the miscellaneous journal, expense account, provision liability, and payout account under **Employees → Configuration → Settings**, or on the company.
4. **End of Service → Accrue Month** posts the movement in the employer-termination liability for the period. The same period cannot be posted twice. Cancel reverses the journal entry and allows a new run.
5. **End of Service → Settle Indemnity** clears the provision and credits the payout account for the amount the law actually requires.
6. **End of Service → WPS Salary Summary** downloads a CSV of net pay, civil ID, and IBAN. This is a bank summary, not the Central Bank of Kuwait fixed-width SIF file.

## How the indemnity is calculated

The pure function is `gcc_payroll_indemnity/services/indemnity_calculator.py`. Money is accumulated in currency minor units and converted with Odoo's `float_round` (half-up). Monetary comparisons use `float_compare` and `float_is_zero`.

Kuwait Private Sector Labor Law No. 6 of 2010, as implemented:

| Rule | Treatment |
| --- | --- |
| Article 51, first five years | 15 wage-days per year |
| Article 51, after five years | 30 wage-days per year (one month on a 30-day basis) |
| Article 51 cap | 18 months of remuneration |
| Day basis | 30 by default, so 15 days is half a month. Change it to 26 on the policy for a working-day basis. |
| Tenure | Calendar anniversaries. The last day worked counts. A start of 1 January 2020 reaches exactly five years on 31 December 2024. |
| Remuneration | Last basic salary plus housing and transport. A raise catches up the whole liability on the next run. Deductions are not part of the indemnity base. |
| Monthly provision | Full Article 51 amount, as if the employer terminated the contract. The journal posts only the movement from the provision already booked. |
| Article 53 resignation | Nothing before 3 years. One half from 3 years through exactly 5 years. Two thirds after 5 years and before 10. Full amount from the 10-year anniversary. |
| End of a fixed term | Same as employer termination. |
| Dismissal for cause | Nothing is paid. A booked provision is released. |

Each service year is rounded on its own, then summed, then capped, then multiplied by the resignation fraction. The run stores that breakdown and posts it on the indemnity record and on the journal entry.

## Accounting

Monthly increase: debit indemnity expense, credit the provision.

Monthly decrease (for example after a salary reduction): debit the provision, credit expense.

Settlement: debit the provision for the booked balance, credit the payout account for the amount payable, and put the difference on expense. A resignation that pays less than the booked liability credits expense. A dismissal with nothing payable releases the whole provision and does not create a bank line.

A rounded movement of zero still records the run, so the period cannot be accrued again, and it does not create an empty journal entry.

Duplicate protection is both a Python `@api.constrains` (overlapping monthly periods and a second open settlement) and partial PostgreSQL unique indexes that ignore cancelled runs.

## Security matrix

Access uses the standard HR groups. Employees are internal users (`base.group_user`) who are not HR officers.

| Action | Employee | HR Officer | HR Manager |
| --- | --- | --- | --- |
| Read own indemnity run | Yes | Yes | Yes |
| Read another employee's run | No | Yes, in the active companies | Yes, in the active companies |
| Edit salary, policy, or accounts | No | No | Yes |
| Post or cancel an accrual or settlement | No | No | Yes |
| Generate the WPS file | No | No | Yes |
| Open the journal entry | No | No | Only with accounting access |

Record rules are global per company, plus an employee rule limited to `employee_id.user_id = user` and an HR rule that restores company-wide read for officers and managers. Journal-entry links are visible only to users in Accounting / Invoicing, because HR does not receive the right to read `account.move` by itself. Posting uses a privileged write after the HR Manager check so the entry can be created without giving every HR manager the full accounting application.

## Run it locally

Docker Compose starts PostgreSQL 16 and Odoo 19. The site is published on port **8072**.

```bash
docker compose up
```

The first start creates the `gcc` database and installs `gcc_payroll_indemnity` and `multi_currency_fx_lock`. Later starts install a module only when it is missing and otherwise just serve it. Sign in as `admin` / `admin`. Configure the four indemnity accounts before posting payroll entries. The generic chart's exchange journal and exchange gain and loss accounts are used when you create an FX adjustment.

Run the addon tests in a separate database:

```bash
docker compose --profile test run --rm odoo-test
```

The test database listens inside the container only. The command runs these addons' tests, not the whole Odoo suite. Odoo is not exposed on the well-known port 8069 from the host.

## Tests

`multi_currency_fx_lock/tests/test_fx_lock.py` covers lock propagation from a sales order to a customer invoice and from a purchase order to a vendor bill, half-up company-currency rounding, rejection of a zero or negative rate, rejection of a currency that would replace the order currency, a balanced FX adjustment payload, and `AccessError` when a salesperson unlocks a rate or an invoicing user overrides it.

`gcc_payroll_indemnity/tests/test_indemnity.py` covers:

- exact five-year, five-year-plus-one-day, one-day, and forty-year cap results
- resignation at the 3, 5, and 10 year boundaries, including the day before each boundary
- dismissal at a zero factor
- negative salary, deductions above gross, accrual dates outside the contract, and a currency other than KWD, USD, or EUR
- a balanced journal entry and the Article 51 chatter note
- salary-increase catch-up
- duplicate and overlapping periods, cancel, and a second run
- the partial unique index rejecting a copied SQL row
- resignation and dismissal settlements
- `AccessError` when an employee reads a colleague's run, and when an employee or HR officer generates the WPS file or posts a run

## Layout

```text
multi_currency_fx_lock/
  models/          rate lock mixin, sale, purchase, and account.move
  security/        group_fx_rate_override
  views/
  tests/test_fx_lock.py
gcc_payroll_indemnity/
  models/          contract fields, policy, accrual, and journal posting
  services/        indemnity_calculator.py, no ORM
  wizards/         monthly accrual, settlement, WPS CSV
  security/        access rights and record rules
  views/
  tests/test_indemnity.py
```
