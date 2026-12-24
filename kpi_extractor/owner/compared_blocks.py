"""A table of percent changes whose period is in a caption over its undated columns: Otis prints "Quarter Ended June 30, 2026
Compared with Quarter Ended June 30, 2025" over "Organic | FX Translation | ... | Total", then the same rows again under
"Six Months Ended June 30, 2026 Compared with ..."."""
from __future__ import annotations

import re
from datetime import date

from ..documents.document import Table, clean

_COMPARED = re.compile(r"\bcompared (?:with|to)\b", re.I)
_ENDED = re.compile(r"\bended\b", re.I)


def _caption(row: list[str]) -> str:
    """The comparison a caption row names; "" for any other row. A spanning cell may repeat over its columns."""
    texts = {clean(cell) for cell in row if clean(cell)}
    text = texts.pop() if len(texts) == 1 else ""
    return text if _COMPARED.search(text) and _ENDED.search(text) else ""


def compared_columns(table: Table, row: int, end: date, duration: str, source, dates_of, duration_of) -> list[int] | None:
    """The columns a percent source's `column_header` names for the period, in the block whose caption stands over `row`;
    none ([]) when that caption names another period. The first block's caption may stand before the table, where it is
    the last comparison named, over rows with no date of their own. None when no caption stands over the row, or its block
    has no one column of that header: the columns are then read as any table's."""
    if source.unit != "percent" or source.instant or not source.column_header:
        return None
    start, text = next(((index, text) for index in range(row - 1, -1, -1) if (text := _caption(table.rows[index]))), (-1, ""))
    if not text:
        if any(dates_of(" ".join(cells)) for cells in table.rows[:row]):
            return None
        text = clean(table.context[-400:])
        if not _COMPARED.search(text[-120:]):
            return None
    halves = _COMPARED.split(text)
    opened = list(_ENDED.finditer(halves[-2]))
    # The current period is what stands right before the last "compared with", from its own "Quarter Ended" on.
    current = halves[-2][max(0, opened[-1].start() - 20):] if opened else ""
    if not dates_of(current) or duration_of(current) is None:
        return None
    if duration_of(current) != duration or not any(abs((day - end).days) <= 6 for day in dates_of(current)):
        return []
    pattern = re.compile(source.column_header, re.I)
    named = {col for cells in table.rows[start + 1:row] if len({clean(cell) for cell in cells if clean(cell)}) > 1
             and not clean(cells[0]) for col, cell in enumerate(cells) if clean(cell) and pattern.search(clean(cell))}
    return sorted(named) if len(named) == 1 else None
