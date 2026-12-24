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
    """The columns a percent source's `column_header` names for the period, in the block whose caption stands over `row`; None when the table has no
    such block: its columns are then read as any table's. The first block's caption may stand before the table, where it is
    the last comparison named; with no caption in the table at all, it counts only for a table whose own header has no
    date. A block of another period, or a header two columns share, gives none either."""
    header = source.column_header if source.unit == "percent" and not source.instant else None
    captions = [(index, text) for index, cells in enumerate(table.rows) if (text := _caption(cells))]
    if not header:
        return None
    if not captions and (any(dates_of(" ".join(cells)) for cells in table.rows[:row])
                         or not _COMPARED.search(clean(table.context[-120:]))):
        return None
    above = [(index, text) for index, text in captions if index < row]
    start, text = above[-1] if above else (-1, clean(table.context[-400:]))
    halves = _COMPARED.split(text)
    if len(halves) < 2:
        return None
    # The current period is what stands right before the last "compared with", from its own "Quarter Ended" on.
    current = halves[-2]
    opened = [match.start() for match in _ENDED.finditer(current)]
    if not opened:
        return None
    current = current[max(0, opened[-1] - 20):]
    if duration_of(current) != duration or not any(abs((day - end).days) <= 6 for day in dates_of(current)):
        return None
    pattern = re.compile(header, re.I)
    named = {col for cells in table.rows[start + 1:row] if not clean(cells[0] if cells else "")
             for col, cell in enumerate(cells) if col and clean(cell) and len({clean(c) for c in cells if clean(c)}) > 1
             and pattern.search(clean(cell))}
    return sorted(named) if len(named) == 1 else None
