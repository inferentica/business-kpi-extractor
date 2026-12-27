"""Rows of one table that say the same but for their date: Boardwalk's rollforward opens with "Total projected operating
revenues under committed firm agreements as of December 31, 2024" and closes with the same words "as of December 31, 2025".
A pattern for the words matches both, and no pattern can name next year's; the row of the period's own date is the one."""
from __future__ import annotations

import re
from datetime import date

from ..documents.document import Table, clean

_DATE_WORDS = re.compile(r"[A-Za-z]{3,9}\.? ?\d{1,2}, ?(?:19|20)\d{2}")


def period_rows(table: Table, rows: list[int], end: date, dates_of) -> list[int]:
    """The rows dated the period's end, where every row matched has one date and the same words around it; else `rows`."""
    labels = [clean(table.rows[row][0]) for row in rows]
    if len(rows) < 2 or len({_DATE_WORDS.sub("", label).lower() for label in labels}) != 1 \
            or any(len(dates_of(label)) != 1 for label in labels):
        return rows
    return [row for row, label in zip(rows, labels) if abs((dates_of(label)[0] - end).days) <= 6] or rows
