"""Reusable multi-period backfill: the periods a disclosure prints for a line (comparative columns, recast tables,
supplemental exhibits and investor decks), and one observation per period across disclosures.

Two layouts are read here beyond the table readers' dated columns (discovery/tables.py):
- a slide grid in running text, as decks converted to HTML print it:
      "As Restated 2026 2025 ($ in millions) Q1 Q2 Q3 Q4 Fiscal Year Q1 Q2 Q3 Q4 Fiscal Year
       Azure $22,384 $24,129 $26,008 $29,417 $101,938 $16,021 $17,337 $18,540 $20,712 $72,610 …"
  each year's columns are its quarters and its fiscal year, in the order printed; a row is its label and exactly one
  figure per column. The grid's title (As Restated, As Reported) is the structure it is printed on;
- a table headed by "Year Ended <Month day>," over year columns (the recast annual report's disaggregation note),
  through tables.column_periods.

A period is the fiscal period the column names (`quarter_end` places a fiscal quarter on the company's calendar); a
multi-period exhibit is never forced into one period, and no period it does not print is made up or computed.

`merge_disclosures` keeps one reading per series, period and basis: the evidence of every disclosure that prints the
same figure, earliest disclosure first (the observation's availability is its earliest verified disclosure); different
figures for one period are held, never chosen by value.
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

from ..documents.document import Document
from ..readers.text_evidence import block_text, printed_figures
from .model import Reading, normalized

_GRID = re.compile(r"(?P<title>As (?:Restated|Reported|Recast|Adjusted))?\s*(?P<years>(?:(?:19|20)\d{2}\s+){1,4})"
                   r"\(\s*\$\s+in\s+(?P<scale>thousands|millions|billions)\s*\)\s+"
                   r"(?P<columns>(?:(?:Q[1-4]|Fiscal Year|FY)\s+)*(?:Q[1-4]|Fiscal Year|FY))\b")
_FIGURE = r"\(?-?\$?\(?[\d,]+(?:\.\d+)?\)?"
_SCALES = {"thousands": Decimal(10) ** 3, "millions": Decimal(10) ** 6, "billions": Decimal(10) ** 9}


def quarter_end(fiscal_year: int, quarter: int, fiscal_year_end: str) -> date:
    """The end of a fiscal quarter (1–4) of the fiscal year named by the calendar year it ends in. `fiscal_year_end` is
    the company's MMDD ("0630")."""
    month = int(fiscal_year_end[:2])
    months_back = 3 * (4 - quarter)
    total = fiscal_year * 12 + (month - 1) - months_back
    year, month0 = divmod(total, 12)
    return date(year, month0 + 1, calendar.monthrange(year, month0 + 1)[1])


@dataclass
class GridRow:
    label: str
    block_id: str
    quote: str
    cells: list[tuple[str, int]]          # (printed figure, offset in the quote)


@dataclass
class Grid:
    title: str                            # "As Restated", "As Reported", "" when untitled
    block_id: str
    header: str
    columns: list[tuple[int, str]]        # (fiscal year, "Q1".."Q4" | "FY")
    scale: Decimal
    rows: list[GridRow] = field(default_factory=list)

    @property
    def structure(self) -> str:
        return {"as restated": "recast", "as recast": "recast", "as adjusted": "recast"}.get(self.title.lower(), "original")


def slide_grids(document: Document) -> list[Grid]:
    """The slide grids of a document, with their rows; a row must sit whole in one block (its evidence is that block)."""
    grids, current = [], None
    for block_id in document.order:
        block = document.blocks.get(block_id)
        if block is None:
            continue
        text = block_text(block.text)
        position = 0
        for match in _GRID.finditer(text):
            if current is not None:
                current.rows += _rows(text[position:match.start()], block_id, text, current)
            years = [int(y) for y in match.group("years").split()]
            labels = ["FY" if c in ("Fiscal Year", "FY") else c for c in re.findall(r"Q[1-4]|Fiscal Year|FY", match.group("columns"))]
            if len(labels) % len(years):
                current = None
                continue
            per = len(labels) // len(years)
            columns = [(years[i // per], labels[i]) for i in range(len(labels))]
            current = Grid((match.group("title") or "").strip(), block_id, match.group(0), columns, _SCALES[match.group("scale")])
            grids.append(current)
            position = match.end()
        if current is not None:
            current.rows += _rows(text[position:], block_id, text, current)
    return grids


def _rows(segment: str, block_id: str, text: str, grid: Grid) -> list[GridRow]:
    n = len(grid.columns)
    pattern = re.compile(r"(?P<label>[A-Za-z][A-Za-z0-9&’',()/\- ]*?)\s+(?P<figures>(?:" + _FIGURE + r"\s+){" + str(n - 1) + "}"
                         + _FIGURE + r")(?=\s|$)")
    out = []
    for match in pattern.finditer(segment):
        quote = match.group(0).strip()
        if text.count(quote) != 1:
            continue
        figures = printed_figures(quote)
        tokens = [(token, offset) for token, offset in figures if offset >= len(match.group("label"))]
        if len(tokens) != n:
            continue
        out.append(GridRow(match.group("label").strip(), block_id, quote, tokens))
    return out


def grid_readings(document: Document, grid: Grid, row: GridRow, fiscal_year_end: str, source=None, raw: bytes | None = None,
                  documents=()) -> list[Reading]:
    """Each period the grid prints for the row, with text evidence reopened in the document's bytes."""
    out = []
    for (year, period), (token, offset) in zip(grid.columns, row.cells):
        number = token.replace("$", "").replace(",", "")
        negative = number.startswith("(") or number.startswith("-")
        value = Decimal(number.strip("()-")) * grid.scale * (-1 if negative else 1)
        end = quarter_end(year, 4 if period == "FY" else int(period[1]), fiscal_year_end)
        evidence = grid_evidence(document, grid, row, token, offset, source, raw)
        out.append(Reading(str(year), period, end.isoformat(), int(value) if value == value.to_integral_value() else value,
                           (evidence,), tuple(documents), "recast" if grid.structure == "recast" else "supplement",
                           source.disclosed_at if source else None))
    return out


def grid_evidence(document: Document, grid: Grid, row: GridRow, token: str, offset: int, source=None, raw: bytes | None = None):
    """Text evidence for one figure of a grid row: the row is the quote (its block), the figure is found in it by code at
    its offset, and the grid's header declares the scale ("($ in millions)") as a table's caption does; the header's own
    block is recorded in the reading. Reopened in the registered bytes when given."""
    from ..evidence import TextLocator
    from ..readers.text_evidence import READER, READER_CONFIG, block_position, block_sha256, reopen_text, unit_words_of
    from ..sources.documents import assemble_evidence
    text = block_text(document.blocks[row.block_id].text)
    locator = TextLocator(block_id=row.block_id, block_index=block_position(document, row.block_id),
                          block_sha256=block_sha256(text), quote=row.quote, value_text=token, value_offset=offset,
                          unit_words=unit_words_of(row.quote))
    reopened = reopen_text(locator, raw, document.url_of(row.block_id)) if source is not None and source.matches(raw) else None
    scale = re.search(r"\(\s*\$\s+in\s+(?:thousands|millions|billions)\s*\)", grid.header)
    return assemble_evidence(locator=locator, printed_text=token, reader=READER, reader_config=READER_CONFIG, source=source,
                             reopened_text=reopened, unit_text="$" if "$" in token else None,
                             scale_text=scale.group(0).strip("() ") if scale else None)


def find_row(grids: list[Grid], label: str, structure: str | None = None) -> tuple[Grid, GridRow] | None:
    """The row printed under this label (normalized) in a grid of this structure; None when absent or printed twice."""
    found = [(g, r) for g in grids if structure in (None, g.structure) for r in g.rows if normalized(r.label) == normalized(label)]
    return found[0] if len(found) == 1 else None


@dataclass
class Disclosed:
    """A reading as one disclosure prints it, for `merge_disclosures`."""
    series: tuple[str, str]
    basis_ref: str
    reading: Reading


def merge_disclosures(items: list[Disclosed]) -> tuple[list[Disclosed], list[str]]:
    """One reading per (series, period, basis): the same figure from several disclosures is one reading with every
    disclosure's evidence, earliest disclosure first; different figures are held (named in the second list)."""
    by: dict[tuple, list[Disclosed]] = {}
    for item in items:
        by.setdefault((item.series, item.reading.fiscal_year, item.reading.fiscal_period, item.basis_ref), []).append(item)
    out, held = [], []
    for key, group in by.items():
        group = sorted(group, key=lambda d: d.reading.disclosed_at or "9999")
        if len({d.reading.value for d in group}) > 1:
            held.append(f"{key[0][0]}.{key[0][1]} {key[1]}-{key[2]}: printed as "
                        + ", ".join(f"{d.reading.value} ({d.reading.disclosed_at})" for d in group))
            continue
        first = group[0]
        evidence = tuple(e for d in group for e in d.reading.evidence)
        documents = tuple({doc["document_ref"]: doc for d in group for doc in d.reading.documents}.values())
        out.append(replace(first, reading=replace(first.reading, evidence=evidence, documents=documents)))
    return out, held


def table_row_readings(document: Document, label: str, fiscal, source=None, raw: bytes | None = None, documents=(),
                       role: str = "recast") -> list[Reading]:
    """Every period column the one table row printed under this label gives (a recast annual report's "Year Ended June
    30, 2026 | 2025 | 2024"): None when no table, or more than one, prints the row with dated columns."""
    from ..documents.table_structure import is_figure
    from ..readers.table_evidence import table_evidence
    from .tables import _amount, _whole, column_periods
    found = []
    for table in document.tables.values():
        columns = [c for c in column_periods(table) if c.months in (3, 12)]
        if not columns:
            continue
        structure = table.structure()
        rows = [row for row in range(structure.header_rows, len(table.rows))
                if normalized(structure.cell(row, 1).row_label) == normalized(label)]
        found += [(table, row, columns) for row in rows]
    if len(found) != 1:
        return []
    table, row, columns = found[0]
    out = []
    for column in columns:
        cell = table.cell(row, column.index)
        if not cell or not is_figure(cell) or (value := _amount(cell, table.declared_scale() or 1.0)) is None:
            continue
        evidence = table_evidence(document, table.id, row, column.index, source, raw)
        year, period = fiscal(column.end, column.months)
        out.append(Reading(year, period, column.end.isoformat(), _whole(value), (evidence,), tuple(documents), role,
                           source.disclosed_at if source else None))
    return out
