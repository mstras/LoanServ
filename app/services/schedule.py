"""Investor distribution schedules.

Distributions are still calculated on every payment as it posts. The schedule only decides when they
become *payable*: an investor on a monthly schedule is owed December's distributions once December has
closed, so they show up as "due" from January 1 and anything collected in January waits for February.

Period ends:  daily = every day · weekly = Sundays · semi-monthly = 15th and last day of the month ·
monthly = month end · quarterly = Mar/Jun/Sep/Dec · semi-annual = Jun 30 & Dec 31 · annual = Dec 31.
"""
from __future__ import annotations

import calendar
from datetime import date, timedelta

FREQUENCIES = {
    "daily": "Daily",
    "weekly": "Weekly",
    "semimonthly": "Semi-monthly",
    "monthly": "Monthly",
    "quarterly": "Quarterly",
    "semiannual": "Semi-annually",
    "annual": "Annually",
}
_MONTHS = {"quarterly": (3, 6, 9, 12), "semiannual": (6, 12), "annual": (12,)}


def _month_end(y: int, m: int) -> date:
    return date(y, m, calendar.monthrange(y, m)[1])


def is_period_end(freq: str, d: date) -> bool:
    if freq == "daily":
        return True
    if freq == "weekly":
        return d.weekday() == 6
    last = d.day == calendar.monthrange(d.year, d.month)[1]
    if freq == "semimonthly":
        return d.day == 15 or last
    if freq == "monthly":
        return last
    return last and d.month in _MONTHS.get(freq, (12,))


def last_closed(freq: str, as_of: date) -> date:
    """The latest period end on or before `as_of` for daily, or strictly before it otherwise.

    Distributions dated on or before this date are payable. Daily includes today's collections.
    """
    if freq == "daily":
        return as_of
    if freq == "weekly":
        return as_of - timedelta(days=as_of.weekday() + 1)  # the previous Sunday
    d = as_of - timedelta(days=1)
    if freq == "semimonthly":
        if is_period_end(freq, d):
            return d
        return date(d.year, d.month, 15) if d.day > 15 else _prev_month_end(d)
    y, m = d.year, d.month
    if is_period_end(freq, d):
        return d
    months = _MONTHS.get(freq)
    while True:
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        if months is None or m in months:
            return _month_end(y, m)


def _prev_month_end(d: date) -> date:
    return d.replace(day=1) - timedelta(days=1)


def next_payable(freq: str, as_of: date) -> date:
    """The next date on which more becomes payable (the day after the current period ends)."""
    if freq == "daily":
        return as_of + timedelta(days=1)
    d = as_of
    while not is_period_end(freq, d):
        d += timedelta(days=1)
    return d + timedelta(days=1)


def period_label(freq: str, end: date) -> str:
    return {"daily": f"{end:%m/%d/%Y}", "weekly": f"week ending {end:%m/%d/%Y}"}.get(freq, f"through {end:%m/%d/%Y}")


def investor_frequency(inv, settings: dict) -> str:
    f = getattr(inv, "distribution_frequency", "") or settings.get("distribution_frequency") or "monthly"
    return f if f in FREQUENCIES else "monthly"
