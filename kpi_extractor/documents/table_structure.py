"""What a table's layout says about a cell: the header levels over its column, the label and sections of its row, and its
spans. Computed from the grid rows and, for HTML tables, the layout they were drawn with (table_grid.GridMeta), by the
columns and rows each cell covers as drawn; tables built from text have no spans and no indentation.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# A cell that is a figure: a number with its sign, parentheses, currency and percent marks, or a dash for none. A year
# or a date heads columns; it is no figure.
_FIGURE = re.compile(r"^[(\-−–]?\s*(?:[A-Z]{0,3}[$€£¥]|US\$)?\s*[(\-−–]?\s*\d[\d,]*(?:\.\d+)?\s*\)?\s*[%x]?\)?$|^\$?\s*[—–-]+$")
_YEAR = re.compile(r"^(?:FY\s*)?(?:19|20)\d{2}$", re.I)
_WORDS = re.compile(r"[A-Za-z]")


def is_figure(cell: str) -> bool:
    cell = (cell or "").strip()
    return bool(cell) and bool(_FIGURE.match(cell)) and not _YEAR.match(cell)


@dataclass(frozen=True)
class CellLayout:
    row_label: str                    # the first cell with words left of the cell, as printed ("" when none)
    column_header: tuple[str, ...]    # every header level over the cell's column, top first
    rowspan: int
    colspan: int


@dataclass(frozen=True)
class TableStructure:
    header_rows: int                              # leading grid rows that head the columns
    sections: tuple[tuple[str, ...], ...]         # per grid row: the section labels above it, outermost first
    table: object                                 # the Table this was computed from

    def cell(self, row: int, col: int) -> CellLayout:
        return cell_layout(self.table, self.header_rows, row, col)


def header_row_count(rows: list[list[str]]) -> int:
    """The leading rows that head columns: those before the first row with a label and a figure. A label alone heads the
    table only as a caption above the column headings ("(in millions)", then the periods); once a row has headed columns,
    a label alone opens a section, and so does one ending in a colon. A table with no row over its columns has none."""
    count, headed = 0, False
    for row in rows:
        label, rest = (row[0] if row else ""), row[1:]
        if label and any(is_figure(cell) for cell in rest):
            break
        if label and not any(rest) and (headed or label.rstrip().endswith(":")):
            break
        headed = headed or any(rest)
        count += 1
    return count if headed else 0


def structure_of(table) -> TableStructure:
    header = header_row_count(table.rows)
    return TableStructure(header, _sections(table.rows, getattr(table, "grid", None), header), table)


def _covering(meta, tr: int, true_col: int):
    """The drawn cell over a drawn column in a drawn row, with the row it starts in: one that starts in this row, or in an
    earlier row and spans down to it."""
    for start in range(tr, -1, -1):
        for cell in meta.cells[start]:
            if cell.true_start <= true_col < cell.true_start + cell.span and start + cell.rowspan > tr:
                return start, cell
    return None


def cell_layout(table, header: int, row: int, col: int) -> CellLayout:
    meta = getattr(table, "grid", None)
    placed = None
    if meta is not None and col < len(meta.used):
        placed = next((c for c in meta.cells[meta.kept[row]] if c.col == meta.used[col]), None)
    if placed is None:   # built from text: no drawn layout, a header cell heads its own column only
        levels = tuple(table.rows[h][col] for h in range(header) if col < len(table.rows[h]) and table.rows[h][col])
        label = next((cell for cell in table.rows[row][:col] if _WORDS.search(cell)), "")
        return CellLayout(label, levels, 1, 1)
    tr, drawn = meta.kept[row], placed.true_col
    levels, seen = [], set()
    for h in range(header):    # each header cell once, in the row it starts, even where a rowspan carries it down
        if (found := _covering(meta, meta.kept[h], drawn)) and found[1].text and id(found[1]) not in seen:
            seen.add(id(found[1]))
            levels.append(found[1].text)
    left = [cell for start in range(tr, -1, -1) for cell in meta.cells[start]
            if start + cell.rowspan > tr and cell.true_start + cell.span <= drawn and _WORDS.search(cell.text)]
    label = min(left, key=lambda cell: cell.true_start).text if left else ""
    return CellLayout(label, tuple(levels), placed.rowspan, placed.span)


def _sections(rows: list[list[str]], meta, header: int) -> tuple[tuple[str, ...], ...]:
    """The section labels above each row: a row with a label and no figures opens a section, nested by its indentation
    where the table indents its labels (a row no deeper than the section's own leaves it); without indentation a new
    section row replaces the last."""
    indents = [meta.indents[tr] for tr in meta.kept] if meta is not None else [0.0] * len(rows)
    indented = len(set(indents)) > 1
    stack: list[tuple[float, str]] = []
    out: list[tuple[str, ...]] = []
    for index, row in enumerate(rows):
        if index < header:
            out.append(())
            continue
        label = row[0] if row else ""
        section = bool(label) and not any(row[1:])
        if section or indented:
            while stack and stack[-1][0] >= indents[index]:
                stack.pop()
        out.append(tuple(text for _, text in stack))
        if section:
            stack.append((indents[index], label))
    return tuple(out)
