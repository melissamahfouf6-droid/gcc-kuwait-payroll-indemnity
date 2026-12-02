# GCC / Kuwait Payroll and End-of-Service Indemnity

Odoo 19 addon `gcc_payroll_indemnity`. It extends the employee contract and accounting so a Kuwait company can configure salary, accrue end-of-service indemnity, post the provision, settle it, and export a WPS-style pay file.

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

The first start creates the `gcc` database and installs `gcc_payroll_indemnity`. Later starts install the module only when it is missing and otherwise just serve it. Sign in as `admin` / `admin`, then configure the four indemnity accounts before posting.

Run the addon tests in a separate database:

```bash
docker compose --profile test run --rm odoo-test
```

The test database listens inside the container only. The command runs this addon's tests, not the whole Odoo suite. Odoo is not exposed on the well-known port 8069 from the host.

## Tests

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
gcc_payroll_indemnity/
  models/          contract fields, policy, accrual, and journal posting
  services/        indemnity_calculator.py, no ORM
  wizards/         monthly accrual, settlement, WPS CSV
  security/        access rights and record rules
  views/
  tests/test_indemnity.py
```
