# Part of GCC Payroll Indemnity. LGPL-3.0.

"""Deterministic end-of-service indemnity.

The default schedule follows Kuwait Private Sector Labor Law No. 6 of 2010:

* Article 51 grants 15 days of remuneration for each of the first five years
  and one month for every year after that, capped at one and a half years of
  remuneration.
* Article 53 reduces that amount when the employee resigns: nothing before
  three years, one half from three years up to and including five years,
  two thirds after five years and before ten, and the full amount from the
  ten-year anniversary.

Tenure is measured by calendar anniversary, not by a 365-day block. The last
working day is included, so a contract that starts on 1 January 2020 reaches
exactly five years on 31 December 2024. Money is accumulated in currency minor
units (fils when the currency has three decimals) and converted back with
``float_round``. Comparisons of monetary amounts use ``float_compare`` and
``float_is_zero``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from dateutil.relativedelta import relativedelta

from odoo.tools.float_utils import float_compare, float_is_zero, float_round

SEPARATION_TERMINATION = 'termination'
SEPARATION_RESIGNATION = 'resignation'
SEPARATION_DISMISSAL = 'dismissal_for_cause'
SEPARATION_END_OF_CONTRACT = 'end_of_contract'
FULL_ENTITLEMENT_SEPARATIONS = (SEPARATION_TERMINATION, SEPARATION_END_OF_CONTRACT)
SEPARATIONS = FULL_ENTITLEMENT_SEPARATIONS + (SEPARATION_RESIGNATION, SEPARATION_DISMISSAL)

# Article 51, expressed as wage-days per service year on a 30-day month,
# so 15 days is half a month and 30 days is one month.
KUWAIT_TIERS = (
    # year_from inclusive, year_to exclusive, days of wage per year
    (0, 5, 15),
    (5, None, 30),
)
# Article 53. An exact anniversary belongs to the band that includes it.
KUWAIT_RESIGNATION_BANDS = (
    # from_years, from_inclusive, to_years, to_inclusive, numerator, denominator
    (0, True, 3, False, 0, 1),
    (3, True, 5, True, 1, 2),
    (5, False, 10, False, 2, 3),
    (10, True, None, False, 1, 1),
)
KUWAIT_DAY_BASIS = 30
KUWAIT_CAP_MONTHS = 18.0
MAX_SERVICE_YEARS = 80


class IndemnityError(ValueError):
    """The inputs cannot produce a statutory indemnity figure."""


@dataclass(frozen=True)
class TierSpec:
    year_from: int
    year_to: int | None
    days_per_year: int


@dataclass(frozen=True)
class BandSpec:
    from_years: int
    from_inclusive: bool
    to_years: int | None
    to_inclusive: bool
    numerator: int
    denominator: int


@dataclass(frozen=True)
class SliceResult:
    service_year: int
    days_worked: int
    days_in_year: int
    days_per_year: int
    amount: float


@dataclass(frozen=True)
class IndemnityResult:
    service_days: int
    completed_years: int
    extra_days: int
    monthly_remuneration: float
    slices: tuple[SliceResult, ...]
    uncapped_amount: float
    cap_amount: float
    cap_applied: bool
    gross_amount: float
    factor_numerator: int
    factor_denominator: int
    entitled_amount: float
    breakdown: str


@dataclass(frozen=True)
class IndemnityInput:
    accrual_start: date
    as_of: date
    monthly_remuneration: float
    precision_digits: int
    day_basis: int
    cap_months: float
    tiers: tuple[TierSpec, ...]
    separation: str
    bands: tuple[BandSpec, ...]
    currency_name: str = ''


def kuwait_tiers():
    return tuple(TierSpec(year_from, year_to, days) for year_from, year_to, days in KUWAIT_TIERS)


def kuwait_bands():
    return tuple(
        BandSpec(start, start_incl, end, end_incl, numerator, denominator)
        for start, start_incl, end, end_incl, numerator, denominator in KUWAIT_RESIGNATION_BANDS
    )


def compute_indemnity(inputs: IndemnityInput) -> IndemnityResult:
    """Return the statutory indemnity due on ``inputs.as_of``."""
    _validate_inputs(inputs)
    monthly = float_round(inputs.monthly_remuneration, precision_digits=inputs.precision_digits)
    service_days, completed_years, extra_days = service_parts(inputs.accrual_start, inputs.as_of)
    monthly_minor = _money_to_minor(monthly, inputs.precision_digits)
    slices, uncapped_minor = _accumulate_slices(
        inputs.accrual_start,
        inputs.as_of,
        monthly_minor,
        inputs.tiers,
        inputs.day_basis,
        inputs.precision_digits,
    )
    cap_minor = _cap_minor(monthly_minor, monthly, inputs.cap_months, inputs.precision_digits)
    uncapped_amount = _minor_to_money(uncapped_minor, inputs.precision_digits)
    cap_amount = _minor_to_money(cap_minor, inputs.precision_digits)
    if float_compare(uncapped_amount, cap_amount, precision_digits=inputs.precision_digits) > 0:
        gross_minor = cap_minor
        cap_applied = True
    else:
        gross_minor = uncapped_minor
        cap_applied = False
    numerator, denominator = _entitlement_factor(
        completed_years, extra_days, inputs.separation, inputs.bands,
    )
    entitled_minor = _div_half_up(gross_minor * numerator, denominator)
    gross_amount = _minor_to_money(gross_minor, inputs.precision_digits)
    entitled_amount = _minor_to_money(entitled_minor, inputs.precision_digits)
    breakdown = _breakdown(
        inputs,
        service_days,
        completed_years,
        extra_days,
        monthly,
        slices,
        uncapped_amount,
        cap_amount,
        cap_applied,
        gross_amount,
        numerator,
        denominator,
        entitled_amount,
    )
    return IndemnityResult(
        service_days=service_days,
        completed_years=completed_years,
        extra_days=extra_days,
        monthly_remuneration=monthly,
        slices=tuple(slices),
        uncapped_amount=uncapped_amount,
        cap_amount=cap_amount,
        cap_applied=cap_applied,
        gross_amount=gross_amount,
        factor_numerator=numerator,
        factor_denominator=denominator,
        entitled_amount=entitled_amount,
        breakdown=breakdown,
    )


def assert_policy_complete(tiers: tuple[TierSpec, ...], bands: tuple[BandSpec, ...]) -> None:
    """Reject a schedule that leaves a year of service or a resignation date uncovered."""
    if not tiers:
        raise IndemnityError('The indemnity schedule needs at least one tenure tier.')
    ordered = tuple(sorted(tiers, key=lambda tier: (tier.year_from, tier.year_to or 10**6)))
    if ordered[0].year_from != 0:
        raise IndemnityError('The first indemnity tier has to start at year 0.')
    for tier in ordered:
        if tier.days_per_year < 0:
            raise IndemnityError('Wage-days per year cannot be negative.')
        if tier.year_to is not None and tier.year_to <= tier.year_from:
            raise IndemnityError('A tier end year must be after its start year.')
    for previous, current in zip(ordered, ordered[1:]):
        if previous.year_to != current.year_from:
            raise IndemnityError('Indemnity tiers must meet without a gap or an overlap.')
    if ordered[-1].year_to is not None:
        raise IndemnityError('The last indemnity tier has to be open-ended.')

    if not bands:
        raise IndemnityError('Resignation bands are required even when termination pays the full amount.')
    for band in bands:
        if band.denominator <= 0 or band.numerator < 0:
            raise IndemnityError('Resignation factors must be a non-negative fraction.')
        if band.to_years is not None and _service_cmp(band.to_years, 0, band.from_years) < 0:
            raise IndemnityError('A resignation band ends before it starts.')
    finite_bounds = [band.from_years for band in bands]
    finite_bounds += [band.to_years for band in bands if band.to_years is not None]
    probe_until = max(finite_bounds) + 1
    for years in range(0, probe_until + 1):
        for extra in (0, 1):
            matches = [band for band in bands if _band_matches(years, extra, band)]
            if len(matches) != 1:
                raise IndemnityError(
                    f'Resignation service of {years} years and {extra} days matches '
                    f'{len(matches)} bands; exactly one band is required.'
                )


def service_parts(start: date, end_inclusive: date) -> tuple[int, int, int]:
    """Return calendar days, completed anniversaries, and days since the last anniversary.

    ``end_inclusive`` is the last day worked. Exactly ``N`` years of service
    therefore falls on the day before the ``N``-year anniversary.
    """
    if end_inclusive < start:
        raise IndemnityError('The as-of date is before the indemnity accrual start date.')
    exclusive = end_inclusive + timedelta(days=1)
    elapsed = relativedelta(exclusive, start)
    completed = elapsed.years
    anniversary = start + relativedelta(years=completed)
    extra_days = (exclusive - anniversary).days
    return (exclusive - start).days, completed, extra_days


def _validate_inputs(inputs: IndemnityInput) -> None:
    if inputs.precision_digits < 0:
        raise IndemnityError('Currency precision cannot be negative.')
    if inputs.day_basis < 1:
        raise IndemnityError('The wage day-basis must be at least one day.')
    if float_compare(inputs.cap_months, 0.0, precision_digits=6) <= 0:
        raise IndemnityError('The indemnity cap must be greater than zero months.')
    if float_compare(inputs.monthly_remuneration, 0.0, precision_digits=inputs.precision_digits) < 0:
        raise IndemnityError('Monthly remuneration cannot be negative.')
    if inputs.separation not in SEPARATIONS:
        raise IndemnityError(f'Unknown separation type {inputs.separation!r}.')
    if not inputs.tiers:
        raise IndemnityError('The indemnity schedule has no tenure tiers.')
    if inputs.as_of < inputs.accrual_start:
        raise IndemnityError('The as-of date is before the indemnity accrual start date.')


def _accumulate_slices(start, end_inclusive, monthly_minor, tiers, day_basis, precision_digits):
    exclusive_end = end_inclusive + timedelta(days=1)
    index = 0
    cursor = start
    total_minor = 0
    slices = []
    while cursor < exclusive_end:
        if index >= MAX_SERVICE_YEARS:
            raise IndemnityError('Service longer than 80 years cannot be accrued by this engine.')
        next_anniversary = start + relativedelta(years=index + 1)
        year_end = min(exclusive_end, next_anniversary)
        days_worked = (year_end - cursor).days
        days_in_year = (next_anniversary - (start + relativedelta(years=index))).days
        if days_in_year <= 0:
            raise IndemnityError('A service year resolved to zero days.')
        days_per_year = _days_per_year(index, tiers)
        slice_minor = _div_half_up(monthly_minor * days_per_year * days_worked, day_basis * days_in_year)
        total_minor += slice_minor
        slices.append(SliceResult(
            service_year=index + 1,
            days_worked=days_worked,
            days_in_year=days_in_year,
            days_per_year=days_per_year,
            amount=_minor_to_money(slice_minor, precision_digits),
        ))
        cursor = next_anniversary
        index += 1
    return slices, total_minor


def _days_per_year(year_index: int, tiers: tuple[TierSpec, ...]) -> int:
    for tier in tiers:
        upper_ok = tier.year_to is None or year_index < tier.year_to
        if year_index >= tier.year_from and upper_ok:
            return tier.days_per_year
    raise IndemnityError(f'No indemnity tier covers service year {year_index + 1}.')


def _cap_minor(monthly_minor, monthly_amount, cap_months, precision_digits) -> int:
    cap_as_months = float_round(cap_months, precision_digits=6)
    whole_months = float_round(round(cap_as_months), precision_digits=6)
    if float_compare(cap_as_months, whole_months, precision_digits=6) == 0:
        return monthly_minor * int(round(cap_as_months))
    cap_amount = float_round(monthly_amount * cap_as_months, precision_digits=precision_digits)
    return _money_to_minor(cap_amount, precision_digits)


def _entitlement_factor(completed_years, extra_days, separation, bands):
    if separation == SEPARATION_DISMISSAL:
        return 0, 1
    if separation in FULL_ENTITLEMENT_SEPARATIONS:
        return 1, 1
    matches = [band for band in bands if _band_matches(completed_years, extra_days, band)]
    if len(matches) != 1:
        raise IndemnityError(
            f'Resignation at {completed_years} years and {extra_days} days matches '
            f'{len(matches)} bands.'
        )
    band = matches[0]
    return band.numerator, band.denominator


def _band_matches(completed_years: int, extra_days: int, band: BandSpec) -> bool:
    compared_to_start = _service_cmp(completed_years, extra_days, band.from_years)
    if band.from_inclusive:
        lower_ok = compared_to_start >= 0
    else:
        lower_ok = compared_to_start > 0
    if not lower_ok or band.to_years is None:
        return lower_ok
    compared_to_end = _service_cmp(completed_years, extra_days, band.to_years)
    if band.to_inclusive:
        return compared_to_end <= 0
    return compared_to_end < 0


def _service_cmp(completed_years: int, extra_days: int, years: int) -> int:
    """Compare tenure with an exact anniversary. Negative means service is shorter."""
    if completed_years < years:
        return -1
    if completed_years > years:
        return 1
    if extra_days == 0:
        return 0
    return 1


def _div_half_up(numerator: int, denominator: int) -> int:
    if denominator <= 0:
        raise IndemnityError('Cannot divide indemnity by zero.')
    if numerator < 0:
        raise IndemnityError('Indemnity minor units cannot be negative before the entitlement factor.')
    return (numerator + denominator // 2) // denominator


def _money_to_minor(amount: float, precision_digits: int) -> int:
    rounded = float_round(amount, precision_digits=precision_digits)
    scale = 10 ** precision_digits
    return int(float_round(rounded * scale, precision_digits=0))


def _minor_to_money(minor: int, precision_digits: int) -> float:
    scale = 10 ** precision_digits
    return float_round(minor / scale, precision_digits=precision_digits)


def _format_amount(amount: float, precision_digits: int) -> str:
    rounded = float_round(amount, precision_digits=precision_digits)
    return f'{rounded:.{precision_digits}f}'


def _breakdown(
    inputs, service_days, completed_years, extra_days, monthly, slices,
    uncapped_amount, cap_amount, cap_applied, gross_amount, numerator, denominator, entitled_amount,
):
    currency = inputs.currency_name or 'currency'
    digits = inputs.precision_digits
    lines = [
        'Kuwait / GCC end-of-service indemnity',
        'Law reference: Kuwait Private Sector Labor Law No. 6 of 2010, Articles 51 and 53.',
        f'Separation: {inputs.separation}',
        f'Accrual start: {inputs.accrual_start.isoformat()}',
        f'As of: {inputs.as_of.isoformat()}',
        (
            f'Service: {completed_years} completed years, {extra_days} days '
            f'into the next year ({service_days} calendar days, last day included).'
        ),
        f'Monthly remuneration: {_format_amount(monthly, digits)} {currency}',
        f'Day basis: {inputs.day_basis}',
        'Each service year is rounded half-up in minor units, then summed.',
        'Slices:',
    ]
    if slices:
        for piece in slices:
            lines.append(
                f'  Year {piece.service_year}: {piece.days_worked}/{piece.days_in_year} days '
                f'x {piece.days_per_year} wage-days = {_format_amount(piece.amount, digits)} {currency}'
            )
    else:
        lines.append('  (no service days)')
    lines.extend([
        f'Uncapped indemnity: {_format_amount(uncapped_amount, digits)} {currency}',
        f'Cap ({_format_amount(inputs.cap_months, 2)} months): {_format_amount(cap_amount, digits)} {currency}',
        f'Cap applied: {"yes" if cap_applied else "no"}',
        f'Gross indemnity after cap: {_format_amount(gross_amount, digits)} {currency}',
        f'Entitlement factor: {numerator}/{denominator}',
        f'Entitled amount: {_format_amount(entitled_amount, digits)} {currency}',
    ])
    if float_is_zero(entitled_amount, precision_digits=digits) and inputs.separation == SEPARATION_DISMISSAL:
        lines.append('Dismissal for cause pays no indemnity. The gross figure is retained for the audit note.')
    return '\n'.join(lines)
