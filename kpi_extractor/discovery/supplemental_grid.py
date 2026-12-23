"""A bounded, generic reader of multi-period supplemental disclosures: recast exhibits, supplemental historical
schedules and investor decks that print one row across several fiscal periods. It knows no issuer and no line: it returns
every row of every multi-period grid it can read with certainty, and the caller (the registry flow's backfill, a fixture)
chooses which row and which basis.

    grids = supplemental_grids(document)                  # every multi-period grid the document prints
    for grid in grids:
        for row in grid.rows:
            for cell in grid_cells(grid, row, fiscal_year_end):   # (label, period, value, printed text, location)
                ...
    readings(document, grid, row, fiscal_year_end, ...)  # the same cells as discovery Readings, with evidence

Two printed layouts, nothing else:
- a TABLE whose header levels name a period over each figure column. A column's period comes from the header text over
  it (spanning headings included): a date (a month, full or abbreviated, and a day, with a year in any level) under a span
  ("Three Months Ended", "Quarter Ended", "Year Ended", ...), or a fiscal label ("Q2 2030", "2031 Q1", "1Q31", "FY2031",
  "H1 2031", "Fiscal Year 2031"). The scale is the one the table declares (its caption or stub, "(Dollars in millions)").
- a TEXT GRID, as decks converted to text print a slide's table in running text: an optional title ("As Restated"), a
  header made of year tokens, one scale clause ("($ in millions)", "(€ in thousands)") and period tokens (Q1–Q4, H1/H2,
  FY, "Fiscal Year", "Full Year"), either as all years then each year's periods in turn ("2031 2030 ($ in millions) Q1 …
  Fiscal Year Q1 … Fiscal Year") or as repeated year-and-periods groups ("FY2030 H1 H2 Full Year FY2031 H1 H2 Full Year");
  then rows of a label and exactly one figure per column, each whole in one text block.

Bounds: a grid whose scale is not printed in the document is not read (no scale is assumed); a column whose header names
no period (a "% Change" column) is not a period; an instant (a balance at a date, no span) is not a period; a row whose
figure count differs from the columns' is not a row; percentages are not figures; a per-share row is not an amount at
the grid's scale and is not read. Periods are the printed ones only:
nothing is computed or carried between grids. A grid's structure is "recast" when its title says so (As Restated, As
Recast, As Adjusted, As Revised), "original" when it says As Reported, and "" when it says nothing."""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from ..documents.document import Document
from ..domain.periods import parse_fiscal_year_parts
from ..readers.text_evidence import block_text, printed_figures

_SCALES = {"thousands": Decimal(10) ** 3, "millions": Decimal(10) ** 6, "billions": Decimal(10) ** 9}
_RECAST = ("restated", "recast", "adjusted", "revised")
_TITLE = r"As\s+(?:Restated|Reported|Previously\s+Reported|Recast|Adjusted|Revised)"
_SCALE = r"\(\s*(?:[$€£¥]|[A-Z]{3})?\s*in\s+(?:thousands|millions|billions)\b[^()]{0,40}\)"
_YEAR = r"(?:FY\s?)?(?:19|20)\d{2}T?\b|FY\d{2}T?\b"
_PERIOD = r"Q[1-4]\b|H[12]\b|Fiscal\s+Year\b|Full\s+Year\b|FY\b"
_TOKEN = re.compile(rf"(?P<scale>{_SCALE})|(?P<year>{_YEAR})|(?P<period>{_PERIOD})", re.I)
_HEADER = re.compile(rf"(?:(?P<title>{_TITLE})\s+)?(?P<body>(?:(?:{_SCALE}|{_YEAR}|{_PERIOD})\s*){{3,80}})", re.I)
_FIGURE = r"\(?-?[$€£¥]?\(?[\d,]+(?:\.\d+)?\)?(?!\s*%)"

# A per-share figure is not an amount at the table's scale ("(Dollars in millions, except per share data)").
_PER_SHARE = re.compile(r"\bper\b[^.]{0,30}\bshares?\b|\bper\s+(?:diluted|basic)\b", re.I)
_MONTH = re.compile(r"\b(Jan|Feb|Mar|Apr|May|June?|July?|Aug|Sept?|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})\b", re.I)
_MONTHS = {name: i + 1 for i, name in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}
_SPANS = ((re.compile(r"\bthree months\b|\bquarters? ended\b|\bthirteen weeks\b|\bthree-month\b", re.I), 3),
          (re.compile(r"\bsix months\b|\btwenty-six weeks\b|\bhalf[- ]year\b", re.I), 6),
          (re.compile(r"\bnine months\b", re.I), 9),
          (re.compile(r"\btwelve months\b|\byears? ended\b|\bfiscal years?\b|\bfull year\b|\bfifty-two weeks\b", re.I), 12))
_LABEL_QUARTER = (re.compile(r"\bQ([1-4])\s*(?:FY\s?)?'?((?:19|20)?\d{2}T?)\b", re.I),     # Q2 2020, Q1 FY26, Q3'24, Q1 2026T
                  re.compile(r"\b((?:19|20)\d{2}T?)\s*Q([1-4])\b", re.I),                   # 2026 Q1, 2026T Q1
                  re.compile(r"\b([1-4])Q\s*'?((?:19|20)?\d{2}T?)\b", re.I))                # 1Q25, 1Q26T
_LABEL_HALF = re.compile(r"\bH([12])\s*(?:FY\s?)?((?:19|20)?\d{2}T?)\b", re.I)
_LABEL_YEAR = re.compile(r"\b(?:FY\s?|Fiscal\s+(?:Year\s+)?|Full\s+Year\s+)((?:19|20)?\d{2}T?)\b", re.I)


def _year(text: str) -> int | str:
    cleaned = text.strip()
    transition = bool(re.search(r"\dT$", cleaned, re.I))
    digits = re.sub(r"\D", "", cleaned)
    year_num = int(digits) if len(digits) == 4 else 2000 + int(digits)
    return f"{year_num}T" if transition else year_num


def quarter_end(fiscal_year: int, quarter: int, fiscal_year_end: str) -> date:
    """The end of a fiscal quarter (1–4) of the fiscal year named by the calendar year it ends in (MMDD year end)."""
    month = int(fiscal_year_end[:2])
    total = fiscal_year * 12 + (month - 1) - 3 * (4 - quarter)
    year, month0 = divmod(total, 12)
    return date(year, month0 + 1, calendar.monthrange(year, month0 + 1)[1])


@dataclass(frozen=True)
class Column:
    """One figure column's printed period: a fiscal label (`year`, `label` in Q1–Q4, H1, H2, FY) or a date (`end`)
    with its span in months. `header` is the text it was read from."""
    index: int
    header: str
    year: int | str | None = None
    label: str | None = None
    end: date | None = None
    months: int | None = None

    def period(self, fiscal_year_end: str | None, fiscal=None) -> tuple[str, str, date, int] | None:
        """(fiscal year, fiscal period, period end, months) on the company's calendar: a fiscal label needs the year end
        (MMDD); a dated column is named by `fiscal(end, months)` when given, else by the year end. None for a span that
        is no quarter, half or year (nine months)."""
        from ..domain.fiscal import fiscal_label
        if self.label is not None:
            if not fiscal_year_end:
                return None
            year_num, _ = parse_fiscal_year_parts(self.year)
            if year_num is None:
                return None
            if self.label == "FY":
                return str(self.year), "FY", quarter_end(year_num, 4, fiscal_year_end), 12
            if self.label.startswith("H"):
                quarter = 2 if self.label == "H1" else 4
                return str(self.year), self.label, quarter_end(year_num, quarter, fiscal_year_end), 6
            return str(self.year), self.label, quarter_end(year_num, int(self.label[1]), fiscal_year_end), 3
        if self.months not in (3, 6, 12):
            return None
        months = 12 if self.months == 12 else 3
        if fiscal is not None:
            year, period = fiscal(self.end, months)
        elif fiscal_year_end:
            year, period = fiscal_label(self.end, fiscal_year_end, annual=months == 12)
        else:
            return None
        if self.months == 6:
            if period not in ("Q2", "Q4"):
                return None
            period = "H1" if period == "Q2" else "H2"
        return year, period, self.end, self.months


@dataclass
class GridRow:
    label: str
    cells: list[tuple[str, int]]                   # (printed figure, offset in quote | column index)
    block_id: str = ""                             # text grids: the block the row sits whole in
    quote: str = ""                                # text grids: the row as printed
    row: int = -1                                  # tables: the row index


@dataclass
class Grid:
    kind: str                                      # "text" | "table"
    anchor: str                                    # the block (text) or table id
    title: str
    header: str
    columns: list[Column]
    scale: Decimal | None
    scale_text: str | None
    rows: list[GridRow] = field(default_factory=list)

    @property
    def structure(self) -> str:
        title = self.title.lower()
        if any(word in title for word in _RECAST):
            return "recast"
        return "original" if "reported" in title else ""


@dataclass(frozen=True)
class Cell:
    """One printed figure of a grid row: what a backfill consumes."""
    label: str
    fiscal_year: str
    fiscal_period: str
    period_end: date
    months: int
    value: Decimal | int
    printed: str
    location: dict


# --- text grids --------------------------------------------------------------------------------------------------------

def _text_columns(body: str) -> tuple[list[Column], str | None] | None:
    tokens = [(m.lastgroup, m.group(0).strip()) for m in _TOKEN.finditer(body)]
    scales = [text for kind, text in tokens if kind == "scale"]
    if len(scales) != 1:
        return None
    seq = [(kind, text) for kind, text in tokens if kind != "scale"]
    years = [i for i, (kind, _text) in enumerate(seq) if kind == "year"]
    if not years or years[0] != 0:
        return None
    labels = lambda items: ["FY" if re.match(r"fiscal|full|fy", t, re.I) else t.upper() for _k, t in items]  # noqa: E731
    columns: list[Column] = []
    if all(i == n for n, i in enumerate(years)):          # all years, then each year's periods in turn
        periods = labels(seq[len(years):])
        if not periods or len(periods) % len(years) or any(k != "period" for k, _t in seq[len(years):]):
            return None
        per = len(periods) // len(years)
        for n, label in enumerate(periods):
            columns.append(Column(n, body.strip(), _year(seq[years[n // per]][1]), label))
    else:                                                 # repeated year-and-periods groups of one size
        groups = [seq[a:b] for a, b in zip(years, years[1:] + [len(seq)])]
        sizes = {len(group) for group in groups}
        if len(sizes) != 1 or sizes == {1} or any(k != "period" for g in groups for k, _t in g[1:]):
            return None
        for group in groups:
            for label in labels(group[1:]):
                columns.append(Column(len(columns), body.strip(), _year(group[0][1]), label))
    if len({(c.year, c.label) for c in columns}) != len(columns):
        return None
    return columns, scales[0]


def _scale_of(text: str | None) -> Decimal | None:
    match = re.search(r"thousands|millions|billions", text or "", re.I)
    return _SCALES[match.group(0).lower()] if match else None


def _text_rows(segment: str, block_id: str, text: str, n: int) -> list[GridRow]:
    pattern = re.compile(r"(?P<label>[A-Za-z][A-Za-z0-9&’',()/\-. ]*?)\s+(?P<figures>(?:" + _FIGURE + r"\s+){" + str(n - 1)
                         + "}" + _FIGURE + r")(?=\s|$)")
    out = []
    for match in pattern.finditer(segment):
        quote = match.group(0).strip()
        if text.count(quote) != 1:
            continue
        label = match.group("label").strip()
        tokens = [(token, offset) for token, offset in printed_figures(quote) if offset >= len(label)]
        if len(tokens) != n or any(token.endswith("%") for token, _o in tokens) or _PER_SHARE.search(label):
            continue
        out.append(GridRow(label, tokens, block_id, quote))
    return out


def text_grids(document: Document) -> list[Grid]:
    grids, current = [], None
    for block_id in document.order:
        block = document.blocks.get(block_id)
        if block is None:
            continue
        text = block_text(block.text)
        position = 0
        for match in _HEADER.finditer(text):
            parsed = _text_columns(match.group("body"))
            if parsed is None:
                continue
            if current is not None:
                current.rows += _text_rows(text[position:match.start()], block_id, text, len(current.columns))
            columns, scale_text = parsed
            current = Grid("text", block_id, re.sub(r"\s+", " ", match.group("title") or ""), match.group(0).strip(), columns,
                           _scale_of(scale_text), scale_text.strip("() "))
            grids.append(current)
            position = match.end()
        if current is not None:
            current.rows += _text_rows(text[position:], block_id, text, len(current.columns))
    return [grid for grid in grids if grid.rows]


# --- tables ------------------------------------------------------------------------------------------------------------

def _span(text: str) -> int | None:
    return next((months for pattern, months in _SPANS if pattern.search(text)), None)


def _column_of(index: int, header: str, stub: str) -> Column | None:
    for pattern in _LABEL_QUARTER:
        if match := pattern.search(header):
            quarter, year = (match.group(2), match.group(1)) if pattern is _LABEL_QUARTER[1] else match.groups()
            return Column(index, header, _year(year), f"Q{quarter}")
    if match := _LABEL_HALF.search(header):
        return Column(index, header, _year(match.group(2)), f"H{match.group(1)}")
    day = _MONTH.search(header) or _MONTH.search(stub)
    years = set(re.findall(r"\b((?:19|20)\d{2})T?\b", header))
    span = _span(header) or _span(stub)
    if day and len(years) == 1 and span:
        try:
            end = date(int(next(iter(years))), _MONTHS[day.group(1).lower()[:3]], int(day.group(2)))
        except ValueError:
            return None
        return Column(index, header, end=end, months=span)
    if match := _LABEL_YEAR.search(header):
        return Column(index, header, _year(match.group(1)), "FY")
    return None


def table_grids(document: Document) -> list[Grid]:
    from ..documents.table_structure import is_figure
    out = []
    for table in document.tables.values():
        structure = table.structure()
        first = structure.header_rows
        if first >= len(table.rows) or first == 0:
            continue
        stub = " ".join(row[0] for row in table.rows[:first] if row and row[0])
        columns, seen, left = [], set(), ""
        for col in range(1, max(len(row) for row in table.rows)):
            header = " ".join(structure.cell(first, col).column_header) if col < len(table.rows[first]) else ""
            # A span printed once over several dated columns ("Quarter Ended" over Dec. 31 | Sept. 30 | ...) heads each of
            # them, as long as no other span or an empty column intervenes.
            if _span(header):
                left = header
            elif not header.strip():
                left = ""
            column = _column_of(col, header, f"{stub} {left}") if header.strip() else None
            key = column and (column.year, column.label, column.end, column.months)
            if column is not None and key not in seen:   # a period headed twice: the amount first ("$ 46 | 48 %")
                seen.add(key)
                columns.append(column)
        if len(columns) < 2:
            continue
        scale = table.declared_scale()
        rows = []
        for r in range(first, len(table.rows)):
            label = structure.cell(r, 1).row_label if len(table.rows[r]) > 1 else ""
            cells = [(table.cell(r, c.index) or "", c.index) for c in columns]
            if not label or _PER_SHARE.search(label) or not all(is_figure(text) and "%" not in text for text, _i in cells):
                continue
            rows.append(GridRow(label.strip(), cells, row=r))
        if rows:
            out.append(Grid("table", table.id, "", stub, columns, Decimal(str(scale)) if scale else None,
                            None, rows))
    return out


# --- the reader --------------------------------------------------------------------------------------------------------

def supplemental_grids(document: Document) -> list[Grid]:
    """Every multi-period grid the document prints (tables first, then text grids), unscaled ones included (their cells
    are not read: `grid_cells` gives none)."""
    return table_grids(document) + text_grids(document)


_NUMBER = re.compile(r"^\(?-?\(?\d[\d,]*(?:\.\d+)?\)?$")


def _value(printed: str, scale: Decimal):
    """The printed amount at the grid's scale, exactly; None for a mark that is no number (a dash for nil)."""
    number = re.sub(r"[$€£¥\s]", "", printed).replace(",", "")
    if not _NUMBER.match(number):
        return None
    negative = number.startswith("(") or number.startswith("-")
    value = Decimal(number.strip("()-")) * scale * (-1 if negative else 1)
    return int(value) if value == value.to_integral_value() else value.normalize()


def grid_cells(grid: Grid, row: GridRow, fiscal_year_end: str | None, fiscal=None) -> list[Cell]:
    """The row's printed figures with their periods: (label, period, value, printed text, location). None for a grid
    whose scale the document does not print. `fiscal`: the company's naming of a dated period ((end, months) -> (fiscal
    year, fiscal period)), when the caller has it; else the fiscal year end (MMDD) names it."""
    if grid.scale is None:
        return []
    out = []
    for column, (printed, where) in zip(grid.columns, row.cells):
        try:
            period = column.period(fiscal_year_end, fiscal)
        except Exception:  # noqa: BLE001 - a date that is no fiscal period end of this company: not a period here
            continue
        if period is None:
            continue
        year, period, end, months = period
        location = ({"kind": "text", "block_id": row.block_id, "offset": where, "quote": row.quote} if grid.kind == "text"
                    else {"kind": "table", "table_id": grid.anchor, "row": row.row, "column": where})
        value = _value(printed, grid.scale)
        if value is None:
            continue
        out.append(Cell(row.label, year, period, end, months, value, printed.strip(), location))
    return out


def rows_labelled(grids: list[Grid], label: str, structure: str | None = None) -> list[tuple[Grid, GridRow]]:
    """Every (grid, row) printed under this label (normalized), in grids of this structure when one is given."""
    from .model import normalized
    return [(grid, row) for grid in grids if structure in (None, grid.structure)
            for row in grid.rows if normalized(row.label) == normalized(label)]


def readings(document: Document, grid: Grid, row: GridRow, fiscal_year_end: str | None, source=None, raw: bytes | None = None,
             documents=(), role: str | None = None, fiscal=None) -> list:
    """The row's cells as discovery Readings, each with its evidence reopened in the document's registered bytes."""
    from .model import Reading
    role = role or ("recast" if grid.structure == "recast" else "supplement")
    out = []
    for cell in grid_cells(grid, row, fiscal_year_end, fiscal):
        if grid.kind == "table":
            from ..readers.table_evidence import table_evidence
            evidence = table_evidence(document, grid.anchor, row.row, cell.location["column"], source, raw)
        else:
            evidence = _text_evidence(document, grid, row, cell, source, raw)
        out.append(Reading(cell.fiscal_year, cell.fiscal_period, cell.period_end.isoformat(), cell.value, (evidence,),
                           tuple(documents), role, source.disclosed_at if source else None))
    return out


def _text_evidence(document: Document, grid: Grid, row: GridRow, cell: Cell, source=None, raw: bytes | None = None):
    """Text evidence for one figure of a text-grid row: the row is the quote (its block), the figure is found in it by code
    at its offset, and the grid's header declares the scale as a table's caption does."""
    from ..evidence import TextLocator
    from ..sources.documents import assemble_evidence
    from ..readers.text_evidence import READER, READER_CONFIG, block_position, block_sha256, reopen_text, unit_words_of
    text = block_text(document.blocks[row.block_id].text)
    locator = TextLocator(block_id=row.block_id, block_index=block_position(document, row.block_id),
                          block_sha256=block_sha256(text), quote=row.quote, value_text=cell.printed,
                          value_offset=cell.location["offset"], unit_words=unit_words_of(row.quote))
    reopened = reopen_text(locator, raw, document.url_of(row.block_id)) if source is not None and source.matches(raw) else None
    currency = next((symbol for symbol in "$€£¥" if symbol in cell.printed), None)
    return assemble_evidence(locator=locator, printed_text=cell.printed, reader=READER, reader_config=READER_CONFIG,
                             source=source, reopened_text=reopened, unit_text=currency, scale_text=grid.scale_text)
