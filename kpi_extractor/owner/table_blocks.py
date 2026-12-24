"""A block of a table that a caption row opens: "Net Premiums Earned by Line of Business" centred over the figures, its
label cell blank, below the same lines' written premiums (Arch Capital's supplement)."""
from __future__ import annotations

import re

from ..documents.document import Table, clean


def _caption(row: list[str]) -> str:
    """A caption row's text: a blank label cell, then one text and no other cell. A row of dates or figures has more
    than one cell; a heading in the label column ("International") opens a section, not a block."""
    if not row or clean(row[0]):
        return ""
    texts = {clean(cell) for cell in row[1:] if clean(cell)}
    return texts.pop() if len(texts) == 1 else ""


def block_rows(table: Table, block: str | None) -> tuple[int, int]:
    """The rows of the block whose caption matches, up to the next caption with letters in it; the whole table when no
    block is asked for, and no row when none, or more than one, matches."""
    if not block:
        return 0, len(table.rows)
    captions = [(index, text) for index, row in enumerate(table.rows)
                if re.search(r"[A-Za-z]", text := _caption(row))]
    opened = [index for index, text in captions if re.fullmatch(block, text, re.I)]
    if len(opened) != 1:
        return 0, 0
    return opened[0] + 1, next((index for index, _ in captions if index > opened[0]), len(table.rows))
