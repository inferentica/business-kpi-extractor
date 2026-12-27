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
    block is asked for, and no row when none, or more than one, matches. The caption asked for may also be a label with
    no other cell (the same supplement's reinsurance page heads its first block so); such a label ends no other block,
    since a section's heading looks the same."""
    if not block:
        return 0, len(table.rows)
    captions = [(index, text) for index, row in enumerate(table.rows)
                if re.search(r"[A-Za-z]", text := _caption(row))]
    labels = [(index, clean(row[0])) for index, row in enumerate(table.rows)
              if row and clean(row[0]) and not any(clean(cell) for cell in row[1:])]
    opened = [index for index, text in captions + labels if re.fullmatch(block, text, re.I)]
    if len(opened) != 1:
        return 0, 0
    return opened[0] + 1, next((index for index, _ in captions if index > opened[0]), len(table.rows))


def empty_columns(table: Table, first: int, text_of) -> set[int]:
    """The columns no row of the table's figures fills: the gaps its grid leaves beside its figures."""
    width = max((len(row) for row in table.rows), default=0)
    return {col for col in range(width) if not any(col < len(row) and text_of(row[col]) for row in table.rows[first:])}


def names_below(rows: list[list[str]], text_of) -> int:
    """How many rows right under a caption name its columns: Viatris repeats "(In millions) | Developed Markets | ... | Total
    Reportable Segments" under "Nine Months Ended", the same table's second block. Such a row holds two texts or more and
    neither a digit nor a dash."""
    texts = [[text for cell in row[1:] if (text := text_of(cell))] for row in rows]
    return next((index for index, cells in enumerate(texts) if len(cells) < 2
                 or any(re.search(r"\d", cell) or not re.search(r"[A-Za-z]", cell) for cell in cells)), len(rows))


_YEAR = re.compile(r"(?:19|20)\d{2}")
_GLUED_MARK = re.compile(r"(?<=[a-z]{3})\d$")


def unmarked(cell: str) -> str:
    """A header's word without the footnote number set right against it: "Constant currency2", "Other3" (Solventum)."""
    return _GLUED_MARK.sub("", cell)


def without_mark(cells: list[str]) -> list[str]:
    """A header row's cells without the footnote number that stands in a cell of its own between the label and the years:
    "Revenues by Type of Service | 2 | 2026 | 2025" (FirstEnergy). One figure cell alone, right before two years or more."""
    filled = [cell for cell in cells if cell]
    marked = len(filled) > 2 and re.fullmatch(r"\(?\d\)?", filled[0]) and all(_YEAR.fullmatch(cell) for cell in filled[1:3])
    return filled[1:] if marked else cells


def repeated_header(rows: list[list[str]], index: int, years_row, duration_of) -> int | None:
    """Where the header of a table's later block starts, when `index` is its row of years: Solventum prints "Six months
    ended June 30, | Increase/(Decrease)" over "2026 | 2025 | ... | Organic growth" below the quarter's own rows. The
    row above the years carries no label and names the block's duration; None for any other row."""
    above = rows[index - 1] if index else []
    if not above or clean(above[0]) or not years_row(rows[index]) or not any(duration_of(clean(cell)) for cell in above[1:]):
        return None
    return index - 1
