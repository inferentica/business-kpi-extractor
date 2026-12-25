"""Header rows that date some columns and compare the rest: Regions' supplement prints "($ amounts in millions, net of
unearned income) | 3Q26 | 2Q26 | ... | 3Q26 vs. 2Q26 | 3Q26 vs. 3Q25", "9/30/2026 | ... | 3Q26 vs. 2Q26" under "Quarter
Ended", and "2026 | 2025 | 2026 vs. 2025" under "Twelve Months Ended December 31". The comparisons are no dates, so the row
read as the table's first figures and none of its columns had a period. Used only where the header's own dates and captions
gave no column (owner/resolve.py)."""
from __future__ import annotations

import re
from datetime import date

from ..documents.document import Table, clean
from .fiscal_headers import header_label
from .period_groups import _MONTH_DAY

_UNITS = re.compile(r"\([^()]*\bin (?:thousands|millions|billions)\b[^()]*\)", re.I)
_YEAR = re.compile(r"(?:19|20)\d{2}")
_DATE = re.compile(r"\d{1,2}/\d{1,2}/(?:\d{4}|\d{2})|[A-Za-z]{3,9}\.? ?\d{1,2}, ?\d{4}")
_QUARTER = re.compile(r"[1-4]Q ?['’]?(?:(?:19|20)\d{2}|\d{2})|Q[1-4] ?['’]?(?:(?:19|20)\d{2}|\d{2})", re.I)
_VERSUS = re.compile(r"\bvs?\.?(?=\s|$)|\bversus\b", re.I)


def _is_period(cell: str) -> bool:
    return bool(_YEAR.fullmatch(cell) or _DATE.fullmatch(cell) or _QUARTER.fullmatch(cell))


def _is_comparison(cell: str) -> bool:
    """"3Q26 vs. 2Q26", "vs. 6/30/2026": periods alone on both sides of the "vs.", the first of them left out or not."""
    sides = [side.strip() for side in _VERSUS.split(cell)]
    return len(sides) == 2 and _is_period(sides[1]) and (not sides[0] or _is_period(sides[0]))


def _periods(row: list[str]) -> dict[int, str]:
    """The columns such a row dates, each with its period's own words; {} for any other row."""
    if not row or not _UNITS.fullmatch(clean(row[0] or "")):
        return {}
    cells = {col: text for col, cell in enumerate(row[1:], 1) if (text := clean(cell or ""))}
    figures = {col: text for col, text in cells.items() if re.search(r"\d", text)}
    periods = {col: text for col, text in figures.items() if _is_period(text)}
    return periods if all(col in periods or _is_comparison(text) for col, text in figures.items()) else {}


def _caption(rows: list[list[str]], col: int, duration_of) -> str:
    """The nearest caption in the unlabelled rows over the header row that spans over `col` and names a duration."""
    for row in reversed(rows):
        if row and clean(row[0] or ""):
            return ""
        text = next((clean(row[at]) for at in range(min(col, len(row) - 1), 0, -1) if clean(row[at] or "")), "")
        if duration_of(text):
            return text
    return ""


def _prints_percent(row: list[str], col: int) -> bool:
    """Whether the cell is a percent, its sign in it or in the cell to its right."""
    beside = clean(row[col + 1] or "") if col + 1 < len(row) else ""
    return "%" in (row[col] or "") or beside.startswith("%")


def compared_header_columns(table: Table, row: int, end: date, duration: str, source, label: tuple[str, str] | None,
                            dates_of, duration_of) -> list[int]:
    """The one column of the period under the nearest such header row above `row`; [] where there is none, two columns
    answer, or the header says nothing of the span a flow needs."""
    if source.column_header:
        return []
    at = next((index for index in range(row - 1, -1, -1) if _periods(table.rows[index])), None)
    if at is None:
        return []

    def is_period(col: int, text: str) -> bool:
        if _QUARTER.fullmatch(text):
            return label is not None and duration == "quarter" and header_label(text) == label
        caption = _caption(table.rows[:at], col, duration_of)
        if not source.instant and duration_of(caption) != duration:
            return False
        day = _MONTH_DAY.search(caption)
        days = dates_of(f"{day.group(0)}, {text}") if _YEAR.fullmatch(text) and day else dates_of(text)
        return any(abs((found - end).days) <= 6 for found in days)

    found = [col for col, text in _periods(table.rows[at]).items() if is_period(col, text)]
    if len(found) != 1 or source.unit == "percent" and not _prints_percent(table.rows[row], found[0]):
        return []  # under a date that heads an amount and its percent, the percent is not the date's own column
    return found
