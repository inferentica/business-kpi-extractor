"""A table whose periods are rows and whose columns name only years: Xylem's reconciliation prints "Orders 2026 | Orders
2025 | % Change Adj. 2026 v. 2025", then its segments under "Nine Months Ended September 30" and again under "Quarter
Ended September 30". The row's period is the caption over it with the header's year; the column is found by its header,
never by its index, which moves with the blank columns the filer leaves (9 in one release, 10 in the next).

A segment note names the whole period in the row and only the segments in its columns: McCormick prints "Consumer | Flavor
Solutions | Total" over "Three months ended May 31, 2026", its annual report over "2025". `column_header` names the column."""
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


def _period_row(row: list[str], annual: bool) -> str:
    """The period a row among the figures names, wherever its one cell stands (a filer's slip puts "Nine months ended August
    31, 2024" in the first figure column), or an annual report's year alone ("2025")."""
    texts = [clean(cell) for cell in row if clean(cell or "")]
    if len(texts) != 1:
        return ""
    return texts[0] if _MONTH_DAY.search(texts[0]) or annual and _YEAR.fullmatch(texts[0]) and clean(row[0]) else ""


def segment_columns(table: Table, row: int, end: date, duration: str, source, first_data_row: int, label,
                    dates_of, duration_of) -> list[int] | None:
    """The column `column_header` names, in a table whose header names no period and whose rows do: that column where the
    period row nearest over `row` is the period read, none ([]) where it is another's. None for any other table. Read before
    the header's own dates: the first period row stands above the first figure, and would date every column of the table."""
    if not source.column_header or source.instant:
        return None
    caption = next((text for index in range(row - 1, -1, -1) if (text := _period_row(table.rows[index], table.annual))), "")
    if not caption:
        return None
    texts: dict[int, list[str]] = {}
    for cells in table.rows[:first_data_row]:
        if _period_row(cells, table.annual):
            continue
        for col, cell in enumerate(cells[1:], 1):
            if text := clean(cell):
                texts.setdefault(col, []).append(text)
    if any(dates_of(text) or duration_of(text) or _YEAR.search(text) for own in texts.values() for text in own):
        return None
    pattern = re.compile(source.column_header, re.I)
    named = [col for col, own in texts.items() if pattern.search(" ".join(own))]
    if len(named) != 1:
        return None
    if _YEAR.fullmatch(caption):
        return named if duration == "fy" and label == (caption, "FY") else []
    days = dates_of(caption)
    if len(days) != 1:
        return None                 # its year is elsewhere: `captioned_columns` reads it
    return named if duration_of(caption) == duration and abs((days[0] - end).days) <= 6 else []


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
