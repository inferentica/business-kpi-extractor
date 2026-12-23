"""Fiscal-period labels from a period end date and the company's fiscal year end (SEC's "MMDD")."""
from __future__ import annotations

import calendar
from datetime import date, timedelta

from .periods import parse_fiscal_year_parts

# 52/53-week years end up to a week either side of the nominal fiscal year end.
_YEAR_END_SLACK = timedelta(days=10)
# Days from the previous fiscal year end to a quarter's end, for every calendar in use: 13-week and month-end quarters
# (91, 182, 273), 12/12/12/16 weeks (84, 168, 252: PepsiCo, Costco) and 16/12/12/12 weeks (112, 196, 280: Kroger),
# with room for a 52/53-week year end that falls a week from its nominal date. A date in no window is off the calendar.
_QUARTER_DAYS = {"Q1": (74, 122), "Q2": (158, 206), "Q3": (242, 290)}
# A month-end guess and the company's own quarter end differ by up to about three and a half weeks (Kroger's 16-week
# first quarter ends late May, Costco's third early May).
_OWN_END_SLACK = timedelta(days=31)


class FiscalCalendarError(ValueError):
    pass


def _nominal_year_end(year: int, fiscal_year_end: str) -> date:
    month, day = int(fiscal_year_end[:2]), int(fiscal_year_end[2:])
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def fiscal_year_end_for(period_end: date, fiscal_year_end: str) -> date:
    """The nominal end of the fiscal year that contains period_end."""
    end = _nominal_year_end(period_end.year, fiscal_year_end)
    if end < period_end - _YEAR_END_SLACK:
        end = _nominal_year_end(period_end.year + 1, fiscal_year_end)
    elif end - period_end > timedelta(days=366) - _YEAR_END_SLACK:
        end = _nominal_year_end(period_end.year - 1, fiscal_year_end)
    return end


def is_transition_fiscal_year(label: str | int | None) -> bool:
    """Whether a fiscal year label carries a transition/nonstandard suffix (e.g. '2026T')."""
    year_num, suffix = parse_fiscal_year_parts(label)
    return year_num is not None and bool(suffix)


def fiscal_year_next(fiscal_year: str | int | None) -> str | None:
    """The following standard fiscal year label ('2025' -> '2026'), or None for nonstandard/transition labels ('2026T')."""
    year_num, suffix = parse_fiscal_year_parts(fiscal_year)
    if year_num is None or suffix:
        return None
    return str(year_num + 1)


def fiscal_label(period_end: date, fiscal_year_end: str, *, annual: bool = False, year_offset: int = 0,
                 allow_nonstandard: bool = False, transition: bool = False) -> tuple[str, str]:
    """(fiscal year, "Q1".."Q4", "FY", or nonstandard transition/stub label when allowed).

    Companies name their fiscal year differently (NVIDIA's FY2027 ends January 2027; Home Depot's fiscal 2025 ends
    February 2026), so year_offset carries the company's own convention, learned from its XBRL filings.
    """
    year_end = fiscal_year_end_for(period_end, fiscal_year_end)
    fiscal_year = str(year_end.year + year_offset)
    if transition:
        return f"{fiscal_year}T", ("FY" if annual else "STUB")
    at_year_end = abs((year_end - period_end).days) <= _YEAR_END_SLACK.days
    if annual:
        if not at_year_end:
            if allow_nonstandard:
                return f"{fiscal_year}T", "FY"
            raise FiscalCalendarError(f"{period_end} is not a fiscal year end ({fiscal_year_end})")
        return fiscal_year, "FY"
    if at_year_end:
        return fiscal_year, "Q4"
    days = (period_end - _nominal_year_end(year_end.year - 1, fiscal_year_end)).days
    quarter = next((name for name, (low, high) in _QUARTER_DAYS.items() if low <= days <= high), None)
    if quarter is None:
        if allow_nonstandard:
            return f"{fiscal_year}T", "STUB"
        raise FiscalCalendarError(f"{period_end} is not a fiscal quarter end ({fiscal_year_end})")
    return fiscal_year, quarter


def nominal_quarter_end_before(filed: date, fiscal_year_end: str, *, min_gap_days: int = 5,
                               own_ends: tuple[date, ...] | list[date] = ()) -> date:
    """The latest fiscal quarter end at least min_gap_days before a filing date. Each month-end guess gives way to the
    company's own quarter end near it (own_ends: its reports' periods), or to the one a year before plus 52 weeks for a
    quarter no report has covered yet, so a week-based calendar's quarter is found: Costco's third quarter of 2025 ended
    on May 11 and was reported on May 29, before the month-end guess of May 31."""
    candidates = []
    for year in (filed.year - 1, filed.year, filed.year + 1):
        year_end = _nominal_year_end(year, fiscal_year_end)
        for months_back in (0, 3, 6, 9):
            month = year_end.month - months_back
            quarter_year = year_end.year
            while month <= 0:
                month += 12
                quarter_year -= 1
            day = min(year_end.day, calendar.monthrange(quarter_year, month)[1])
            # Month-end fiscal calendars keep quarters on month ends (e.g. Jun 30 for a Dec 31 year end).
            if year_end.day == calendar.monthrange(year_end.year, year_end.month)[1]:
                day = calendar.monthrange(quarter_year, month)[1]
            candidates.append(_own_end(date(quarter_year, month, day), own_ends))
    eligible = [candidate for candidate in candidates if candidate <= filed - timedelta(days=min_gap_days)]
    return max(eligible)


def _own_end(nominal: date, own_ends) -> date:
    near = [end for end in own_ends if abs(end - nominal) <= _OWN_END_SLACK]
    if near:
        return min(near, key=lambda end: abs(end - nominal))
    # Only a week-based calendar moves a year on by 52 weeks: a quarter that ended on its month-end date a year ago
    # (June 30) ends on it again, not on June 29. A week-based end a day or two from the month-end guess still moves on:
    # Samsara's and Ulta's third quarter ended November 1, 2025, so the next ended October 31, 2026, not October 30.
    year_ago = date(nominal.year - 1, nominal.month, min(nominal.day, calendar.monthrange(nominal.year - 1, nominal.month)[1]))
    weekly = _week_based(own_ends)
    projected = [_moved_on(end, own_ends) for end in own_ends if (weekly or abs(end - year_ago) > timedelta(days=3))
                 and abs(end + timedelta(weeks=52) - nominal) <= _OWN_END_SLACK]
    return min(projected, key=lambda end: abs(end - nominal)) if projected else nominal


def _moved_on(year_ago_end: date, own_ends) -> date:
    """A quarter end a year after `year_ago_end`: this year's previous quarter end plus the quarter's own length a year
    ago, where both are known; else 52 weeks on. A 53-week year moves every later quarter a week: Darden's and General
    Mills' second quarter of fiscal 2027 ended November 29, 2026 (13 weeks after August 30), not November 22, 52 weeks
    after November 23, 2025. Unequal quarters keep their lengths (Costco's 12 and 16 weeks)."""
    earlier = [end for end in own_ends if end < year_ago_end - timedelta(days=30)]
    if earlier:
        previous = max(earlier)
        nearby = [end for end in own_ends if abs(end - (previous + timedelta(weeks=52))) <= timedelta(days=14)]
        if nearby:
            this_previous = min(nearby, key=lambda end: abs(end - (previous + timedelta(weeks=52))))
            return this_previous + (year_ago_end - previous)
    return year_ago_end + timedelta(weeks=52)


def _week_based(own_ends) -> bool:
    """Whether the company's own period ends run on whole weeks: every gap between them is a multiple of seven days (three
    ends at least). A month-end calendar's quarters are 90 to 92 days apart, so one of its gaps never is."""
    ends = sorted(set(own_ends))
    return len(ends) >= 3 and all((later - earlier).days % 7 == 0 for earlier, later in zip(ends, ends[1:]))


def _offset_votes(samples: list[tuple[date, str, bool]], fiscal_year_end: str) -> dict[int, int]:
    votes: dict[int, int] = {}
    for period_end, reported_year, annual in samples:
        year_num, suffix = parse_fiscal_year_parts(reported_year)
        if year_num is None or suffix:
            continue
        offset = year_num - fiscal_year_end_for(period_end, fiscal_year_end).year
        if offset in (-1, 0, 1):
            votes[offset] = votes.get(offset, 0) + (2 if annual else 1)  # a year's report names the year it closes
    return votes


def learn_year_offset(samples: list[tuple[date, str, bool]], fiscal_year_end: str) -> int:
    """The company's fiscal-year naming offset from (period end, reported fiscal year, annual) samples: the offset most
    of them give, an annual report's sample counting twice; on a tie, the newest sample's (samples come newest first)."""
    votes = _offset_votes(samples, fiscal_year_end)
    if not votes:
        return 0
    best = max(votes.values())
    order = [year_num - fiscal_year_end_for(end, fiscal_year_end).year
             for end, year, _a in samples
             for year_num, suffix in (parse_fiscal_year_parts(year),)
             if year_num is not None and not suffix]
    return next(offset for offset in order if votes.get(offset) == best)


def offset_lead(samples: list[tuple[date, str, bool]], fiscal_year_end: str) -> int:
    """How many votes the leading offset has over the next."""
    counts = sorted(_offset_votes(samples, fiscal_year_end).values(), reverse=True) + [0, 0]
    return counts[0] - counts[1]


_ANNUAL_FORMS = ("10-K", "20-F", "40-F")


def with_first_year(filings: list, since: date, fiscal_year_end: str | None) -> list:
    """The filings filed since `since`, and the earlier quarterly ones of the fiscal year the first of them covers: a
    window always starts at a fiscal year's Q1 (owner, 2026-11-13), going beyond its quarters when it would open
    mid-year. A year begun in Q2 or Q3 cannot have its Q4, the year less three quarters, and its year-ago columns
    (Amazon's Q2 2016 10-Q gives Q2 2015) need the year's first report (Q1 2016's, for Q1 2015). Only that one fiscal
    year: its own year-ago quarters complete the year before and reach no further. A filing's period is its own
    (an earnings release's) or the quarter end before its filing date (a 10-Q's)."""
    inside = [ref for ref in filings if ref.filed >= since]
    if not inside or not fiscal_year_end:
        return inside

    def period(ref) -> date:
        return getattr(ref, "period_end", None) or nominal_quarter_end_before(ref.filed, fiscal_year_end)
    first = min(inside, key=lambda ref: ref.filed)
    year_end = fiscal_year_end_for(period(first), fiscal_year_end)
    start = _nominal_year_end(year_end.year - 1, fiscal_year_end) + _YEAR_END_SLACK
    return [ref for ref in filings if ref.filed >= since or (ref.form not in _ANNUAL_FORMS and period(ref) > start)]
