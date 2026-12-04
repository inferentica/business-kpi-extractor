"""An HTML table on a column grid, and what the grid is made of: the rows the readers use, and the layout (spans,
indentation, the table's heading) the evidence locator needs.

SEC tables put "$" and ")" in cells of their own and give headers a colspan over them, so after folding, a wide header is
placed on the first numeric column it spans; that keeps "2026" above the 2026 values. A cell that spans rows (rowspan)
holds its columns in the rows below it, so the cells after it sit where they are drawn.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .cells import clean

# Cells SEC tables split off their number: currency signs before it, closing parentheses and percent signs after it.
LEADING_SYMBOLS = {"$", "US$", "NT$", "€", "£", "¥", "C$", "A$", "HK$", "RMB", "(", "($", "$("}
TRAILING_SYMBOLS = {"%", ")", "%)", ")%", "pts", "bps"}
_AMOUNT = re.compile(r"[^\w]*\d[\d,.]*\s*[%)]*")
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_HEADING_CHARS = 120
_INDENT = re.compile(r"(?:padding-left|margin-left|text-indent)\s*:\s*(-?[\d.]+)\s*(px|pt|em|rem|%|in)?", re.I)
_INDENT_UNITS = {"px": 1.0, "pt": 1.333, "em": 16.0, "rem": 16.0, "%": 1.0, "in": 96.0, None: 1.0}


@dataclass
class RawCell:
    """A cell with text: where the grid puts it (`start`, the column it was placed on, `col`: a wide number cell sits on
    the last column it spans), how many columns and rows it covers, and where the table draws it (`true_start`). The grid
    counts a rowspan cell's columns in its own row only, so below one the grid's columns can be left of the drawn ones;
    the readers' grid is kept as it is, and the layout a locator names is the drawn one."""
    start: int
    span: int
    rowspan: int
    text: str
    col: int = -1
    true_start: int = -1

    @property
    def true_col(self) -> int:
        """The drawn column of the cell as placed."""
        return self.true_start + (self.col - self.start)


@dataclass
class GridMeta:
    """What the grid was made from: every row's cells as drawn (`cells[tr]`), the columns kept (`used`, as drawn), the
    drawn rows kept as grid rows (`kept`) and each drawn row's label indentation."""
    cells: list[list[RawCell]] = field(default_factory=list)
    used: list[int] = field(default_factory=list)
    kept: list[int] = field(default_factory=list)
    indents: list[float] = field(default_factory=list)


def _span(value, limit: int = 1000) -> int:
    text = str(value or "1")
    return min(max(int(text), 1), limit) if text.isdigit() else 1


def _indent(tr_cells) -> float:
    """How far a row's label is indented: its first cell's padding, margin or text-indent (or a run of non-breaking
    spaces), in pixels; 0 where it has none, or where the row's first cell is no label."""
    for cell in tr_cells:
        text = cell.text_content()
        if not clean(text):
            continue
        if not re.search(r"[A-Za-z]", text):
            return 0.0
        lead = len(text) - len(text.lstrip("\xa0 \t"))
        for element in cell.xpath(".|.//*[@style]"):
            if (match := _INDENT.search(element.get("style") or "")):
                return float(match.group(1)) * _INDENT_UNITS[(match.group(2) or "").lower() or None] + 4.0 * lead
        return 4.0 * lead
    return 0.0


def table_grid(element) -> tuple[list[list[str]], GridMeta]:
    """Rows on a column grid, with split-off symbols folded back into their numbers, and the layout they came from."""
    drawn: list[list[RawCell]] = []
    indents: list[float] = []
    occupied: dict[int, int] = {}      # drawn column -> rows below the current one a rowspan still holds
    width = 0
    for tr in element.xpath(".//tr"):
        cells: list[RawCell] = []
        column = drawn_column = 0
        row_cells = tr.xpath("./td|./th")
        for cell in row_cells:
            while occupied.get(drawn_column, 0) > 0:
                drawn_column += 1
            text = clean(cell.text_content())
            span, rowspan = _span(cell.get("colspan")), _span(cell.get("rowspan"), 100)
            if text:
                cells.append(RawCell(column, span, rowspan, text, true_start=drawn_column))
            if rowspan > 1:
                for held in range(drawn_column, drawn_column + span):
                    occupied[held] = max(occupied.get(held, 0), rowspan)
            column += span
            drawn_column += span
        width = max(width, column)
        occupied = {held: left - 1 for held, left in occupied.items() if left - 1 > 0}
        drawn.append(cells)
        indents.append(_indent(row_cells))
    folded: list[list[RawCell]] = []
    for cells in drawn:
        positions = [""] * width
        for cell in cells:
            positions[cell.start] = cell.text
        positions = fold_symbols(positions)
        folded.append([RawCell(c.start, c.span, c.rowspan, positions[c.start], true_start=c.true_start) for c in cells if positions[c.start]])
    # Numbers are right-aligned: a wide number cell belongs to the last column it spans. TSMC's reports give the "$"
    # row's number a narrower cell than the rows below it, but every amount in a column ends at the same grid line.
    right_edges: dict[int, int] = {}
    for cells in folded:
        for cell in cells:
            if cell.span > 1 and _AMOUNT.fullmatch(cell.text):
                right_edges[cell.start + cell.span - 1] = right_edges.get(cell.start + cell.span - 1, 0) + 1
    numeric_columns = {cell.start for cells in folded for cell in cells if cell.span == 1 and re.search(r"\d", cell.text)}
    numeric_columns |= {column for column, rows in right_edges.items() if rows >= 2}
    grid = []
    for cells in folded:
        row = [""] * width
        for cell in cells:
            anchors = [column for column in range(cell.start, cell.start + cell.span) if column in numeric_columns] if cell.span > 1 else []
            column = anchors[0] if anchors else cell.start
            row[column] = f"{row[column]} {cell.text}".strip() if row[column] else cell.text
            cell.col = column
        grid.append(row)
    used = [column for column in range(width) if any(row[column] for row in grid)]
    kept = [index for index, row in enumerate(grid) if any(row[column] for column in used)]
    rows = [[grid[index][column] for column in used] for index in kept]
    return rows, GridMeta(folded, used, kept, indents)


def fold_symbols(cells: list[str]) -> list[str]:
    cells = list(cells)
    for index, text in enumerate(cells):
        if text in LEADING_SYMBOLS:
            target = next((j for j in range(index + 1, len(cells)) if cells[j]), None)
            if target is not None and re.search(r"\d", cells[target]):
                cells[target] = f"{text}{cells[target]}"
                cells[index] = ""
    for index, text in enumerate(cells):
        if text in TRAILING_SYMBOLS:
            target = next((j for j in range(index - 1, -1, -1) if cells[j]), None)
            if target is not None and re.search(r"\d", cells[target]):
                cells[target] = f"{cells[target]}{text}"
                cells[index] = ""
    return cells


def _heading_text(element) -> str | None:
    """The heading an element is: an h1-h6, or a short line set wholly in bold (releases head their tables that way)."""
    tag = element.tag.lower() if isinstance(element.tag, str) else ""
    if tag in _HEADING_TAGS:
        return clean(element.text_content()) or None
    if tag in {"p", "div"} and not element.xpath(".//table|.//p|.//div|.//h1|.//h2|.//h3|.//h4|.//h5|.//h6"):
        text = clean(element.text_content())
        if not text or len(text) > _HEADING_CHARS:
            return None
        bold = clean(" ".join(node.text_content() for node in element.xpath(".//b|.//strong")))
        styled = re.search(r"font-weight\s*:\s*(?:bold|[6-9]00)", element.get("style") or "", re.I)
        if bold == text or styled:
            return text
    return None


def table_headings(root, tables: list) -> dict[int, str]:
    """The nearest heading above each top-level table (by its position among `tables`), in document order; "" before
    any heading."""
    wanted = {id(table): index for index, table in enumerate(tables)}
    headings: dict[int, str] = {}
    current = ""
    for element in root.iter():
        if id(element) in wanted:
            headings[wanted[id(element)]] = current
        elif isinstance(element.tag, str) and not element.xpath("ancestor::table"):
            if (text := _heading_text(element)) is not None:
                current = text
    return headings
