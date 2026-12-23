"""HTML table evidence (contract v2, kind "table"): a cell located by its table, row and column as the document draws
them, and reopened in the document's bytes.

The locator names the table (the reader's stable id and its position among the file's tables, with the heading above it),
the row (its label, its place and the sections it sits under) and the column (its place and every header level over it,
colspans and rowspans resolved to the columns they cover), and holds the cell text exactly as printed ("(1,234)"). It also
records where a unit or scale was declared (a row's label, a column's header, or the table's caption), so a reopening in a
document whose units differ finds nothing. `reopen_table` parses the bytes again and returns the cell text only when the
same table, row label, sections, header levels and unit declaration are there.
"""
from __future__ import annotations

import re

from ..documents.document import _DECLARED_CURRENCIES, Document, Table, declared_currency, parse_document
from ..documents.table_grid import LEADING_SYMBOLS, TRAILING_SYMBOLS
from ..evidence import Evidence, TableLocator, config_fingerprint
from ..rules.scale import _PER_UNIT_KPI, _column_scale_words, row_amount_words, table_scale_words
from ..sources.documents import SourceDocument, assemble_evidence

READER = "html-table"
_CONFIG = {"parser": "documents.parse_document (lxml html)", "layout": "documents.table_grid", "structure": "documents.table_structure",
           "leading_symbols": sorted(LEADING_SYMBOLS), "trailing_symbols": sorted(TRAILING_SYMBOLS),
           "units": "rules.scale (row, column, table)", "row_label": "first cell with letters left of the column",
           "no_header_levels": "partial",
           "currency": "cell, scale words, the column's sign above in its block, the table's declaration",
           "own_measure": "percent, bps and per-unit rows take no table units", "version": 3}
READER_CONFIG = config_fingerprint(_CONFIG)
_CURRENCY = re.compile(r"(?<![\w])(?:[A-Z]{1,3}\$|[$€£¥])")
# A row label naming its own measure: a percent or basis points ("Net interest margin (%)", "Spread (bps)").
_HEADER_CURRENCY = re.compile(r"^\s*(RMB|[A-Z]{1,3}\$|USD|EUR|GBP|JPY|CNY|HKD|TWD|KRW|INR|CAD|AUD|CHF|SEK|DKK|NOK|BRL|MXN|SGD)\s*$")
_OWN_MEASURE = re.compile(r"%|\bpercent(?:age)?\b|\bbps\b|\bbasis points?\b", re.I)
_PREFIX = re.compile(r"^([A-Z]+_)?")


def table_units(table: Table, row: int, col: int) -> tuple[str | None, str | None, str | None]:
    """The unit and scale words in scope of a cell and where they were declared: (unit_text, scale_text, unit_scope).
    The row's own words, else its column's header, else the table's caption or header (rules.scale); all as printed."""
    cell = table.rows[row][col] if col < len(table.rows[row]) else ""
    label = " ".join(table.rows[row][:col])
    # A row of another measure never takes the table's amount units: a printed percent carries its own mark; a label
    # naming a percent or basis points is the row's unit; a per-unit row (per share, a price) is in units, not millions.
    if "%" in cell or "bps" in cell.lower():
        return None, None, None
    if own := _OWN_MEASURE.search(label):
        return own.group(0), None, "row"
    found = row_amount_words(table, " ".join(table.rows[row]))
    scope = "row" if isinstance(found, tuple) else None
    if scope is None and _PER_UNIT_KPI.search(label):
        mark = _CURRENCY.search(cell)
        return (mark.group(0) if mark else None), None, None
    if scope is None and (column := _column_scale_words(table, row, col)):
        found, scope = column, "column"
    if scope is None and (declared := table_scale_words(table)):
        found, scope = declared, "table"
    scale_text = found[1].strip("() ,") if scope and isinstance(found, tuple) else None
    mark = _CURRENCY.search(cell) or (_CURRENCY.search(scale_text) if scale_text else None)
    if mark or scope == "row":   # a row stating its own scale ("(in thousands of accounts)") takes no other currency
        return (mark.group(0) if mark else None), scale_text, scope
    return _column_sign(table, row, col) or _declared(table), scale_text, scope


def _column_sign(table: Table, row: int, col: int) -> str | None:
    """The currency sign printed above the cell in its column, within its block of figures: the sign a financial table
    prints on a block's first line only ("$ 48,925" over "6,012"). The block ends at the first cell above with no
    figure (a heading row), so a count or a share under another heading never takes it."""
    for above in range(row - 1, -1, -1):
        text = table.rows[above][col] if col < len(table.rows[above]) else ""
        if not any(char.isdigit() for char in text) or "%" in text:
            # The block's heading cell: when it is exactly a currency mark or code ("RMB", "US$", "USD"), it names the
            # currency of the figures under it (Alibaba's results tables head each column so).
            head = _HEADER_CURRENCY.match(text or "")
            return head.group(1) if head else None
        if mark := _CURRENCY.search(text):
            return mark.group(0)
    return None


def _declared(table: Table) -> str | None:
    """The currency the table's own amount declaration names, as printed ("in millions of euros", "(NT$ in
    thousands)"): only where documents.declared_currency finds exactly one, in the caption or the header rows."""
    text = f"{table.context[-160:]} {' '.join(' '.join(cells) for cells in table.rows[:3])}"
    code = declared_currency(text)
    if code is None:
        return None
    match = next((pattern.search(text) for pattern, found in _DECLARED_CURRENCIES if found == code and pattern.search(text)),
                 None)
    return match.group(0) if match else None


def table_evidence(document: Document, table_id: str, row: int, col: int, source: SourceDocument | None = None,
                   raw_bytes: bytes | None = None, *, disclosure_role: str = "direct", version: str | None = None,
                   config: dict | None = None, encoding: str | None = None,
                   _reopened_doc: Document | None = None) -> Evidence:
    """The evidence for the cell at (row, col) of a parsed table. With the registered document's bytes (their hash must be
    the registration's) the locator is reopened there, and a match makes the record reproducible; with no bytes, other
    bytes, a column with no header over it, or a reopening that finds other text, it is partial."""
    table = document.tables[table_id]
    text = table.cell(row, col)
    if text is None:
        raise ValueError(f"table {table_id} has no printed cell at row {row}, column {col}")
    structure = table.structure()
    layout = structure.cell(row, col)
    unit_text, scale_text, scope = table_units(table, row, col)
    locator = TableLocator(table=table.id, table_index=table.index, heading=table.heading, section=structure.sections[row],
                           row_label=layout.row_label, row_index=row, column_header=layout.column_header, column_index=col,
                           cell_text=text, spans={"row": layout.rowspan, "col": layout.colspan}, unit_scope=scope)
    reopened = None
    if source is not None and source.matches(raw_bytes):
        reopened = reopen_table(locator, raw_bytes, document.url_of(table_id), unit_text=unit_text, scale_text=scale_text,
                                encoding=encoding, _reopened_doc=_reopened_doc)
    return assemble_evidence(locator=locator, printed_text=text, reader=READER,
                             reader_config=config_fingerprint(config) if config else READER_CONFIG, source=source,
                             reopened_text=reopened, disclosure_role=disclosure_role, unit_text=unit_text,
                             scale_text=scale_text, version=version)


def reopen_table(locator: TableLocator, raw_bytes: bytes, url: str = "", *, unit_text: str | None = None,
                 scale_text: str | None = None, encoding: str | None = None,
                 _reopened_doc: Document | None = None) -> str | None:
    """The cell's printed text found again in the document's bytes (the bytes the document was parsed from), or None. The
    document is parsed again; the table is found by its id and must be at the locator's position with the locator's
    heading; the row at its index must have the locator's label and sections, and the column at its index the locator's
    header levels; the unit and scale words in scope there (and where they were declared) must be the ones the evidence
    states (pass them as the evidence carries them: None for none)."""
    prefix = _PREFIX.match(locator.table).group(1) or ""
    if _reopened_doc is not None:
        document = _reopened_doc
    else:
        try:  # decoded as the reader decoded them (`encoding`), else parsed as bytes
            document = parse_document(raw_bytes.decode(encoding, errors="replace") if encoding else raw_bytes, url, prefix)
        except (ValueError, TypeError):
            return None
    table = document.tables.get(locator.table)
    if table is None or table.index != locator.table_index or table.heading != locator.heading:
        return None
    row, col = locator.row_index, locator.column_index
    if not (0 <= row < len(table.rows)) or not (0 <= col < len(table.rows[row])):
        return None
    structure = table.structure()
    layout = structure.cell(row, col)
    if layout.row_label != locator.row_label or structure.sections[row] != tuple(locator.section) \
            or layout.column_header != tuple(locator.column_header) or not locator.column_header:
        return None
    if locator.spans is not None and (layout.rowspan, layout.colspan) != (locator.spans.get("row"), locator.spans.get("col")):
        return None
    if table_units(table, row, col) != (unit_text, scale_text, locator.unit_scope):
        return None
    text = table.cell(row, col)
    return text if text == locator.cell_text else None
