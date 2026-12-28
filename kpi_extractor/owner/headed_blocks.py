"""Tables printed as blocks, each headed by a row of its own that carries the block's period.

Charles River's organic growth schedule heads each block with the period in the label cell and the segments beside it:
"Three Months Ended September 26, 2026 | Total CRL | DSA Segment | ...", then "Nine Months Ended ..." over the same rows.
Molson Coors' volume table repeats the dates beside each segment's name, under one caption for the whole table:
"Americas | September 30, 2026 | September 30, 2025 | Change", then "EMEA&APAC | September 30, 2026 | ..."."""
from __future__ import annotations

import re
from datetime import date
from typing import Callable

from ..documents.document import Table, clean


def _texts(row: list[str]) -> dict[int, str]:
    return {col: text for col, cell in enumerate(row[1:], 1) if (text := clean(cell or ""))}


def _period_heads_names(row: list[str], dates_of: Callable, duration_of: Callable) -> bool:
    """The label cell is one period, the cells beside it two names or more, none with a figure in it."""
    label = clean(row[0] or "") if row else ""
    names = _texts(row) if row else {}
    return len(names) > 1 and len(dates_of(label)) == 1 and duration_of(label) is not None \
        and all(re.search(r"[A-Za-z]", name) and not re.search(r"\d", name) for name in names.values())


def names_dated_block(row: list[str], dates_of: Callable) -> bool:
    """A row that names a block and heads its columns with two whole dates or more; any other cell is words ("Change")."""
    label = clean(row[0] or "") if row else ""
    if not re.search(r"[A-Za-z]", label) or re.search(r"\d", label) or label.startswith("("):
        return False
    cells = list(_texts(row).values())
    dated = [cell for cell in cells if len(dates_of(cell)) == 1]
    return len(dated) > 1 and all(re.search(r"[A-Za-z]{3}", cell) and (cell in dated or not re.search(r"\d", cell)) for cell in cells)


def _only_duration(table: Table, before: int, duration_of: Callable) -> str | None:
    """The one duration captioned above the table's first block; None where the caption names several, or none."""
    named = {found for row in table.rows[:before] for cell in row[1:] if (found := duration_of(clean(cell or "")))}
    return named.pop() if len(named) == 1 else None


def headed_block_columns(table: Table, row: int, end: date, duration: str, source, dates_of: Callable,
                         duration_of: Callable) -> list[int] | None:
    """The period's columns in the block over `row`; [] when that block is another period's. None when the table is not
    printed in such blocks, or its caption leaves the span open: the columns are then read as any table's."""
    if source.instant:
        return None
    near = lambda text: any(abs((day - end).days) <= 6 for day in dates_of(text))  # noqa: E731
    if source.column_header:
        heads = next((cells for cells in reversed(table.rows[:row]) if _period_heads_names(cells, dates_of, duration_of)), None)
        if heads is not None:
            label = clean(heads[0])
            if duration_of(label) != duration or not near(label):
                return []
            return [col for col, name in _texts(heads).items() if re.search(source.column_header, name, re.I)]
        return None
    blocks = [index for index, cells in enumerate(table.rows) if names_dated_block(cells, dates_of)]
    if len(blocks) < 2 or row < blocks[0] or (span := _only_duration(table, blocks[0], duration_of)) is None:
        return None
    if span != duration:
        return []
    found = [col for col, text in _texts(table.rows[max(index for index in blocks if index < row)]).items() if near(text)] \
        if row > blocks[0] else []
    return found if len(found) == 1 else []
