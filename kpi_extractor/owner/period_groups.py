"""Columns grouped under a period: Synchrony's average balance table prints "Sep 30, 2026" once over "Average Balance |
Interest Income/ Expense | Average Yield/ Rate", then "Jun 30, 2026" over the same three, so only the first of each three
stands under its date. Its 10-K heads the groups by year alone, "Years ended December 31" standing in the label column, and
its platform tables have such a caption over one column a year. A table of one period alone prints its date once over every
column: Jacobs's segment table heads "Infrastructure & Advanced Facilities | PA Consulting | Total" with "For the Three
Months Ended / December 26, 2025", which stood over the first of them only."""
from __future__ import annotations

import re
from datetime import date

from ..documents.document import clean

_YEAR = re.compile(r"(?:19|20)\d{2}")
_MONTH_DAY = re.compile(r"\bended\s+[A-Za-z]{3,9}\.? ?\d{1,2}\b(?!,? ?(?:19|20)\d{2})", re.I)
_PERCENT = re.compile(r"\(?-?\d[\d.,]*\)?\s*%+")
_MARK = re.compile(r"\(\w{1,2}\)|\s")


def _period_row(header: list[list[str]], dates_of) -> int | None:
    """The one header row whose cells are all periods, each a date or a year."""
    found = [index for index, row in enumerate(header) if (cells := [cell for cell in row[1:] if cell])
             and all(_YEAR.fullmatch(cell) or len(dates_of(cell)) == 1 for cell in cells)]
    return found[0] if len(found) == 1 else None


def _caption_over(header: list[list[str]], at: int, col: int, duration_of) -> str:
    """The nearest duration caption above the period row that spans over `col`; "" when none does."""
    for row in reversed(header[:at]):
        text = next((row[index] for index in range(min(col, len(row) - 1), 0, -1) if row[index]), "")
        if duration_of(text):
            return text
    return ""


def _without_percents(rows: list[list[str]]) -> list[list[str]]:
    """The rows over the first labelled row of percents: in a table of percents alone (Fortive's core revenue growth) no
    row holds an amount, so every row was passed as header."""
    first = next((index for index, row in enumerate(rows) if row and row[0] and any(_PERCENT.fullmatch(cell) for cell in row[1:])),
                 len(rows))
    return rows[:first]


def _one_period(header: list[list[str]], at: int, over: list[str]) -> bool:
    """Whether the one period row's date is the whole table's: a duration caption over it, and no row down to it with a
    second heading, which could set columns apart from the period ("Three Months Ended | Change")."""
    return bool(over and over[0]) and all(sum(bool(cell) for cell in row[1:]) <= 1 for row in header[:at + 1])


def grouped_columns(rows: list[list[str]], above: list[list[str]], end: date, duration: str, source,
                    dates_of, duration_of) -> list[int] | None:
    """The column of the period in a table whose header (`rows`) groups its columns by period: the one `column_header`
    names inside the period's group, or the group's only column. None when the header is not of this kind or the column
    stands under its own date, which any table's reader finds; none ([]) when no group is the period's, or the header
    names two of its columns. Every group must hold the same column headers in the same order: only then is a column
    without a date sure to be of the date to its left. A table of one period is one group (`_one_period`), and what it
    leaves open (another period, two columns named) is None. `above` is every row over the one read."""
    if source.instant or any(row and duration_of(clean(row[0] or "")) and not any(clean(cell or "") for cell in row[1:])
                             for row in above):
        return None  # a caption row of its own over the figures names their period (owner/period_captions.py)
    header = _without_percents([[clean(cell or "") for cell in row] for row in rows])
    at = _period_row(header, dates_of)
    if at is None:
        return None
    width = max(len(row) for row in header)
    starts = [col for col, cell in enumerate(header[at]) if col and cell]
    own = {col: " ".join(row[col] for row in header[at + 1:] if col < len(row) and row[col]) for col in range(1, width)}
    groups = [[(col - start, own[col]) for col in range(start, stop) if own[col]]
              for start, stop in zip(starts, [*starts[1:], width])]
    over = [_caption_over(header, at, start, duration_of) for start in starts]
    alone = len(groups) == 1
    if alone and not (source.column_header and _one_period(header, at, over)
                      and not any(_YEAR.search(text) for _, text in groups[0])):
        return None
    unread = None if alone else []
    if len({tuple((offset, _MARK.sub("", text).lower()) for offset, text in group) for group in groups}) > 1:
        return None
    label = next((row[0] for row in header if row and duration_of(row[0])), "")
    in_label = bool(label) and not any(over) and not any(duration_of(header[at][start]) for start in starts)
    if source.column_header:
        pattern = re.compile(source.column_header, re.I)
        named = [offset for offset, text in groups[0] if pattern.search(text)]
        if not named or named == [0] and not in_label:
            return None
    else:
        if groups[0] or not in_label:
            return None
        named = [0]
    if len(named) > 1:
        return unread

    def is_period(start: int, caption: str) -> bool:
        cell = header[at][start]
        span = duration_of(cell) or duration_of(caption or label)
        day = _MONTH_DAY.search(caption or label)
        days = dates_of(cell) or (dates_of(f"{day.group(0)}, {cell}") if day else [])
        return span == duration and any(abs((found - end).days) <= 6 for found in days)

    columns = [start + named[0] for start, caption in zip(starts, over) if is_period(start, caption)]
    return columns if len(columns) == 1 else unread
