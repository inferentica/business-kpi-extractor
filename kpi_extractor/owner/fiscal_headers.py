"""Release columns headed by fiscal quarter, with no date: NetApp's "Q2 FY27", "Q1'FY22", "Q4 FY'16" and "FY 2016".

The resolver picks a column by the dates in its header (owner/resolve.py). A header that names only a fiscal quarter
dates nothing, and a fixed column index is never stored (it ties the wrong column when a layout shifts, VTR 2026-12-09).
So the refresh gives the resolver the period's own fiscal label as well as its end, and a column whose header names that
very label is the period's column. The label comes from the company's own stored calendar: a stored row of the same end
(within a week, as 52/53-week years move), or, for the quarter after the newest stored year, its place in the year after.
A header naming another label, or none, is never taken; dated headers keep precedence.
"""
from __future__ import annotations

import re
from datetime import date

_QUARTER = re.compile(r"\bQ\s*([1-4])\s*['’]?\s*(?:F\s*Y|FY)\s*['’]?\s*((?:19|20)?\d{2})\b", re.I)
_YEAR_QUARTER = re.compile(r"(?<![A-Za-z0-9])F\s*Y\s*['’]?\s*((?:19|20)?\d{2})\s*[-/ ]?\s*Q\s*([1-4])\b", re.I)
_YEAR = re.compile(r"(?<![A-Za-z0-9])F\s*Y\s*['’]?\s*((?:19|20)?\d{2})\b", re.I)
# "3Q26" and "Q3 2026": a quarter with its year and no "FY" (Regions' supplement), the whole of the header.
_BARE_QUARTER = re.compile(r"(?:([1-4])Q|Q([1-4])) ?['’]?((?:19|20)\d{2}|\d{2})", re.I)
_DAYS = 6          # the resolver's own tolerance for a dated column (owner/resolve.py `_pick_columns`)


def _year(text: str) -> str:
    return text if len(text) == 4 else f"20{text}"


def header_label(text: str) -> tuple[str, str] | None:
    """The one fiscal period a column header names: ("2027", "Q2") for "Q2 FY27", ("2016", "FY") for "FY 2016"; None
    for a header naming none or more than one."""
    if bare := _BARE_QUARTER.fullmatch((text or "").strip()):
        return _year(bare.group(3)), f"Q{bare.group(1) or bare.group(2)}"
    quarters = {(_year(m.group(2)), f"Q{m.group(1)}") for m in _QUARTER.finditer(text or "")}
    quarters |= {(_year(m.group(1)), f"Q{m.group(2)}") for m in _YEAR_QUARTER.finditer(text or "")}
    rest = _YEAR_QUARTER.sub(" ", _QUARTER.sub(" ", text or ""))
    years = {(_year(m.group(1)), "FY") for m in _YEAR.finditer(rest)}
    found = quarters | years
    return next(iter(found)) if len(found) == 1 else None


def fiscal_label(end: date, duration: str, values: list[dict]) -> tuple[str, str] | None:
    """The fiscal label of the period ending `end` (`duration` "quarter" or "fy"), from the stored rows' calendar."""
    if duration not in ("quarter", "fy"):
        return None
    # A year ends with its fourth quarter: at 10-K time only the Q4 row (from the release) may be stored.
    wanted = ("FY", "Q4") if duration == "fy" else ("Q1", "Q2", "Q3", "Q4")
    for row in values:
        stored = _day(row.get("period_end"))
        if stored and row.get("fiscal_period") in wanted and abs((stored - end).days) <= _DAYS:
            return str(row["fiscal_year"]), "FY" if duration == "fy" else row["fiscal_period"]
    # A period after the newest stored year: its place in the following year, counted in quarters of ~13 weeks.
    years = [(_day(row.get("period_end")), str(row["fiscal_year"])) for row in values
             if row.get("fiscal_period") in ("Q4", "FY") and _day(row.get("period_end"))]
    if not years:
        return None
    last_end, last_year = max(years)
    days = (end - last_end).days
    if not 80 <= days <= 380 or not last_year.isdigit():
        return None
    year = str(int(last_year) + 1)
    if duration == "fy":
        return (year, "FY") if days >= 357 else None
    quarter = round(days / 91.3)
    return (year, f"Q{quarter}") if 1 <= quarter <= 4 and abs(days - quarter * 91.3) <= 14 else None


def _day(value) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def in_year(period: date, year: int) -> date:
    """The filing's own period of report moved to another year ("2025" beside "2026" in a report for September 30, 2026
    is September 30, 2025); a 29 February moves to the 28th."""
    try:
        return period.replace(year=year)
    except ValueError:
        return period.replace(year=year, day=28)
