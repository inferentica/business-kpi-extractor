"""Columns headed by a fiscal year over a quarter: STERIS prints "FY 2027 | FY 2026 | FY 2027 | FY 2026" and, in the row
below, "Q2 | Q2 | YTD | YTD". The dates stand only in the label cell above them ("For the Periods Ending September 30, 2026
and 2025"), so read by date both years' columns are one day's. Here a column is the period its own two cells name, matched
with the period's fiscal label (owner/fiscal_headers.py); the pair of rows is printed again inside the table and the nearest
one above the row read counts."""
from __future__ import annotations

import re

from ..documents.document import Table, clean

_FISCAL_YEAR = re.compile(r"F\s?Y\s?['’]?\s?((?:19|20)\d{2})", re.I)
_SPAN = re.compile(r"Q[1-4]|YTD", re.I)


def _headed(years: list[str], spans: list[str]) -> dict[int, tuple[str, str]] | None:
    """Each column's (fiscal year, span) when the two rows are such a pair: under every year one span, and nothing else."""
    above = {col: match.group(1) if (match := _FISCAL_YEAR.fullmatch(text)) else None
             for col, cell in enumerate(years[1:], 1) if (text := clean(cell or ""))}
    below = {col: text.upper() if _SPAN.fullmatch(text) else None
             for col, cell in enumerate(spans[1:], 1) if (text := clean(cell or ""))}
    if not above or above.keys() != below.keys() or None in above.values() or None in below.values():
        return None
    return {col: (above[col], below[col]) for col in above}


def fiscal_year_columns(table: Table, row: int, duration: str, source, label: tuple[str, str] | None) -> list[int] | None:
    """The column of the period `label` names under the nearest such pair above `row`; None where the table has none or the
    period has no label, [] where no column, or more than one, is the period's. "YTD" is the year only beside a fourth
    quarter's column; a balance at the year's end stands under the fourth quarter."""
    if label is None or source.column_header or duration not in ("quarter", "fy"):
        return None
    headed = next((found for index in range(row - 1, 0, -1)
                   if (found := _headed(table.rows[index - 1], table.rows[index]))), None)
    if headed is None:
        return None
    year, period = label
    if period != "FY":
        wanted = period
    elif (year, "Q4") not in headed.values():
        return []
    else:
        wanted = "Q4" if source.instant else "YTD"
    columns = [col for col, named in headed.items() if named == (year, wanted)]
    return columns if len(columns) == 1 else []
