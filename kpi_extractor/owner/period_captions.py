"""A table whose periods are rows and whose columns name only years: Xylem's reconciliation prints "Orders 2026 | Orders
2025 | % Change Adj. 2026 v. 2025", then its segments under "Nine Months Ended September 30" and again under "Quarter
Ended September 30". The row's period is the caption over it with the header's year; the column is found by its header,
never by its index, which moves with the blank columns the filer leaves (9 in one release, 10 in the next)."""
from __future__ import annotations

import re
from datetime import date

from ..documents.document import Table, clean

_YEAR = re.compile(r"(?:19|20)\d{2}")
_MONTH_DAY = re.compile(r"\bended\s+[A-Za-z]{3,9}\.? ?\d{1,2}\b", re.I)


def _caption(row: list[str]) -> str:
    """The period a row of its own names in the label column ("Quarter Ended June 30"); "" for any other row."""
    label = clean(row[0]) if row else ""
    return label if _MONTH_DAY.search(label) and not any(clean(cell) for cell in row[1:]) else ""


def captioned_columns(table: Table, row: int, end: date, duration: str, source, first_data_row: int,
                      dates_of, duration_of) -> list[int]:
    """The column of the period in the block whose period caption stands nearest over `row`; none when that caption names
    another period or span, or when the header leaves the column open. A column headed by one year is that year's; a
    percent column named by `column_header` with no year of its own is the change to the header's latest year."""
    caption = next((text for index in range(row - 1, -1, -1) if (text := _caption(table.rows[index]))), "")
    if source.unit == "percent" and not source.column_header:
        return []  # an unnamed percent would be read from the year's own column, which holds an amount
    if not caption or duration_of(caption) != duration or len(dates_of(caption)) > 1:
        return []
    header = [cells for cells in table.rows[:first_data_row] if not _caption(cells)]
    texts, years = {}, {}
    for cells in header:
        for col, cell in enumerate(cells[1:], 1):
            text = clean(cell)
            if text:
                texts.setdefault(col, []).append(text)
                if _YEAR.fullmatch(text):
                    years.setdefault(col, set()).add(int(text))
    if not years:
        return []

    def is_period(year: int) -> bool:
        days = dates_of(caption) or dates_of(f"{caption.rstrip(' ,:')}, {year}")
        return any(day.year == year and abs((day - end).days) <= 6 for day in days)

    dated = [col for col, own in years.items() if len(own) == 1 and is_period(next(iter(own)))]
    if source.column_header:
        pattern = re.compile(source.column_header, re.I)
        named = [col for col, cells in texts.items() if pattern.search(" ".join(cells))]
        latest = is_period(max(year for own in years.values() for year in own))
        dated = [col for col in named if col in dated
                 or source.unit == "percent" and not source.instant and latest and col not in years]
    return dated if len(dated) == 1 else []
