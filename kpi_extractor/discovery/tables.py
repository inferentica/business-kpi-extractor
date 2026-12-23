"""HTML table discovery: new rows of known tables, and new breakdown or operating-statistics tables.

A table is read as the existing parser draws it (documents.parse_document; header levels, sections and row labels from
documents.table_structure); each cell a discovery reads carries reopenable table evidence (readers.table_evidence): the
table's identity, section, row label, every header level over the column, its unit and scale words and its text.

What counts as a breakdown is structural: a block of labelled figure rows inside one section, closed by a row whose label
starts with "Total" and whose figure in the block's current period column is exactly the sum of the rows above it (at the
printed precision). A block belongs to a known group when its section is the group's known section and it prints at
least one of the group's known labels; its other rows are new rows of that group, and the group's known labels it no
longer prints are a reporting change. A block no known group claims is a new table only when its total names revenue or
sales (a currency breakdown) — or it is an operating-statistics block (figures that are not currency amounts), whose rows
are kept visible as unsupported until a definition for counts and averages is established. Nothing else in a statement
becomes a candidate.

A row's candidate signature is its group, section, row label, the block's total row (its economic scope) and the scope and
basis words over it (equivalence.SCOPE_WORDS: discontinued, external, intersegment, as restated, ...); a new table's group
key carries the same total and scope. Two printings of a row are one candidate only when all of these agree (the notes
and the MD&A printing one block); a block under scope words is a known group's only when the group's section states them.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from ..documents.document import Document, Table, parse_number
from ..documents.table_structure import is_figure
from ..domain.units import UnitDescriptor
from ..readers.table_evidence import table_evidence
from .equivalence import scope_words, total_scope
from .model import Discovery, Known, Reading, normalized, slug

_MONTHS = {name: index + 1 for index, name in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"])}
_MONTH_DAY = re.compile(r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})\b", re.I)
_YEAR = re.compile(r"\b((?:19|20)\d{2})\b")
_SPANS = ((re.compile(r"\bthree months\b|\bquarter ended\b|\b(?:thirteen|fourteen|13|14)[- ]weeks?\b", re.I), 3),
          (re.compile(r"\bsix months\b|\b(?:twenty-six|26)[- ]weeks?\b|\bhalf year\b", re.I), 6),
          (re.compile(r"\bnine months\b|\b(?:thirty-nine|39)[- ]weeks?\b", re.I), 9),
          (re.compile(r"\btwelve months\b|\byears? ended\b|\bfiscal year\b|\b(?:fifty-two|fifty-three|52|53)[- ]weeks?\b", re.I), 12),
          (re.compile(r"\b(?:stub|transition)\s+period\b", re.I), -1))
_INSTANT_CUE = re.compile(r"\b(?:as of|at|balance(?:s)? as of|ended)\b", re.I)
_TOTAL = re.compile(r"^total\b", re.I)
_REVENUE_TOTAL = re.compile(r"^(?!.*\b(?:costs?|expenses?)\b).*\b(revenues?|sales)\b", re.I)
_BOILERPLATE_HEADING = re.compile(
    r"\b(?:table of contents|signatures?|index to|exhibits?|executive compensation|director compensation|"
    r"stock option|restricted stock units?|shareholder vote|proxy statement|legal proceedings|"
    r"forward-looking|risk factors?)\b", re.I)
_BPS_RE = re.compile(r"^\(?([+-]?\d[\d,]*(?:\.\d+)?)\)?\s*(?:bps|basis points?)\.?$", re.I)
_RATIO_RE = re.compile(r"^\(?([+-]?\d[\d,]*(?:\.\d+)?)\)?\s*x$", re.I)
_CUR_SYM_MAP = {"$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY"}


@dataclass(frozen=True)
class Column:
    index: int
    end: date
    months: int
    instant: bool = False


def column_periods(table: Table, *, include_instants: bool = False) -> list[Column]:
    """The columns whose header levels name one period: a month and day with a year (in one level or across them) and a
    span ("Three Months Ended", "Year Ended", "53 Weeks"), or — when `include_instants=True` — instant snapshot headers
    ("As of September 30, 2026" or standalone dated balance headers)."""
    structure = table.structure()
    first = structure.header_rows
    if first >= len(table.rows):
        return []
    out, left = [], None
    stub = " ".join(row[0] for row in table.rows[:first] if row and row[0])
    stub_day = _MONTH_DAY.search(stub)
    stub_span = next((span for pattern, span in _SPANS if pattern.search(stub)), None)
    stub_instant = bool(stub_day and stub_span is None and _INSTANT_CUE.search(stub))
    for col in range(1, max(len(row) for row in table.rows)):
        header = " ".join(structure.cell(first, col).column_header) if col < len(table.rows[first]) else ""
        day, years = _MONTH_DAY.search(header), _YEAR.findall(header)
        months = next((span for pattern, span in _SPANS if pattern.search(header)), None)
        is_inst = False
        if years and not day and months is None and left is None and stub_day:
            if stub_span is not None:
                day, months = stub_day, stub_span
            elif include_instants and stub_instant:
                day, months, is_inst = stub_day, 0, True
        if day and months is not None:
            left = (day, months, False)
        elif include_instants and day and years and months is None:
            months, is_inst = 0, True
            left = (day, 0, True)
        elif years and not day and months is None and left is not None:
            day, months, is_inst = left
        else:
            left = None if not header.strip() or not years else left
        if not day or len(set(years)) != 1 or months is None:
            continue
        if is_inst and not include_instants:
            continue
        try:
            column = Column(col, date(int(years[0]), _MONTHS[day.group(1).lower()], int(day.group(2))), months, is_inst)
        except ValueError:
            continue
        if not any((c.end, c.months, c.instant) == (column.end, column.months, column.instant) for c in out):
            out.append(column)
    return out


def _amount(cell: str, scale: float) -> Decimal | None:
    parsed = parse_number(cell)
    if parsed is None or parsed.percent:
        return None
    return Decimal(str(parsed.value)) * Decimal(str(scale))


def _typed_cell(cell: str, scale: float, operating: bool = False) -> tuple[Decimal, str, str | None, dict] | None:
    """Parse any numeric cell preserving `%`, `bps`, `x` ratios, currencies, and counts with typed `unit_descriptor`."""
    raw = (cell or "").strip()
    if not raw:
        return None
    if m := _BPS_RE.match(raw):
        val = Decimal(m.group(1).replace(",", ""))
        if raw.startswith("(") and raw.endswith(")"):
            val = -val
        return val, "bps", None, UnitDescriptor("canonical", "basis_points", "bps",
                                                original_source_representation=raw).to_dict()
    if m := _RATIO_RE.match(raw):
        val = Decimal(m.group(1).replace(",", ""))
        if raw.startswith("(") and raw.endswith(")"):
            val = -val
        return val, "ratio", None, UnitDescriptor("canonical", "ratio_multiple", "ratio",
                                                  original_source_representation=raw).to_dict()
    parsed = parse_number(raw)
    if parsed is None:
        return None
    if parsed.percent:
        return Decimal(str(parsed.value)), "percent", None, UnitDescriptor(
            "canonical", "percentage", "percent", original_source_representation=raw).to_dict()
    sym = next((s for s in _CUR_SYM_MAP if s in raw), None)
    if sym and not operating:
        cur = _CUR_SYM_MAP[sym]
        return (Decimal(str(parsed.value)) * Decimal(str(scale)), "currency", cur,
                UnitDescriptor("canonical", "monetary_currency", cur, currency=cur,
                               original_source_representation=raw).to_dict())
    val = Decimal(str(parsed.value)) * (Decimal(1) if operating else Decimal(str(scale)))
    if operating:
        return val, "count", None, UnitDescriptor("canonical", "discrete_count", "count",
                                                  original_source_representation=raw).to_dict()
    return val, "unknown", None, UnitDescriptor("unknown", "unknown", "unknown",
                                                original_source_representation=raw).to_dict()


@dataclass
class Block:
    table: Table
    section: str
    rows: list[int]           # the member rows
    total: int                # the total row
    columns: list[Column]

    def label(self, row: int) -> str:
        return self.table.structure().cell(row, 1).row_label

    @property
    def current(self) -> Column:
        """The block's own period: the latest column (a quarter before a year ending the same day). Filings print the
        prior year first or last; the order never decides."""
        return max(self.columns, key=lambda c: (c.end, -c.months))


def block_scope(block: Block, row: int | None = None) -> list[str]:
    """The scope and basis words over a row of a block (equivalence.SCOPE_WORDS): the table's heading, the sections over
    the row, the block's total row and the header levels of its current column. The running text before a table is not
    read: it names the measures of several tables at once ("revenue … and intersegment revenue")."""
    table, structure = block.table, block.table.structure()
    row = block.rows[0] if row is None else row
    header = structure.cell(row, block.current.index).column_header
    return scope_words(table.heading or "", block.section, " ".join(structure.sections[row]), block.label(block.total),
                       " ".join(header))


_OPERATING = re.compile(r"\b(payers?|subscribers?|users?|customers?|members?|accounts?|units?|stores?|employees?|"
                        r"rpp|arpu|arppu|per (?:payer|user|subscriber|unit|member))\b", re.I)


def _heading(cells: list[str]) -> str:
    """A row with no figure heads what follows by its first words ("Payers:" may sit in the second cell); a parenthetical
    note ("(Change calculated using non-rounded numbers)") heads nothing."""
    text = next((cell for cell in cells if cell and cell.strip()), "")
    return "" if text.lstrip().startswith("(") else text


def blocks(table: Table, *, open_discovery: bool = False, max_rows: int = 40) -> list[Block]:
    """The breakdown blocks of a table. In strict mode (`open_discovery=False`), requires `months in (3, 12)` and an
    exact-sum Total (or operating section). In `open_discovery=True` mode, also captures dated instant/6M/9M/stub
    blocks and generic labelled numeric tables outside boilerplate/TOC/compensation sections."""
    columns = column_periods(table, include_instants=open_discovery)
    if not open_discovery:
        columns = [c for c in columns if c.months in (3, 12)]
    if not columns:
        return []
    if open_discovery and _BOILERPLATE_HEADING.search(f"{table.heading or ''} {table.context[-200:]}"):
        return []
    structure, current = table.structure(), columns[0]
    out, section, members = [], "", []
    for row in range(structure.header_rows, len(table.rows)):
        cells = table.rows[row]
        label = cells[0] if cells else ""
        has_num = current.index < len(cells) and (
            is_figure(cells[current.index]) or (open_discovery and _typed_cell(cells[current.index], 1.0) is not None)
        )
        if not has_num:
            if (heading := _heading(cells)) or not members:
                if open_discovery and len(members) >= 2 and len(members) <= max_rows:
                    out.append(Block(table, section, list(members), members[-1], columns))
                section, members = heading or section, []
            continue
        if _TOTAL.match(label) and members:
            values = [parse_number(table.rows[m][current.index]) for m in members]
            total = parse_number(cells[current.index])
            labels = [table.rows[m][0] if table.rows[m] else "" for m in members]
            additive = total is not None and all(v is not None for v in values) and \
                sum(Decimal(str(v.value)) for v in values) == Decimal(str(total.value))
            if (additive or _OPERATING.search(section) or open_discovery) and not any(_TOTAL.match(text) for text in labels):
                out.append(Block(table, section, list(members), row, columns))
            members = []
            continue
        members.append(row)
    if open_discovery and len(members) >= 2 and len(members) <= max_rows:
        out.append(Block(table, section, list(members), members[-1], columns))
    return out


class TableDiscovery:
    """Table discovery over one document against the known structure. `fiscal(end, months)` names a period; `source` and
    `raw` are the document's registration and bytes, so each cell's evidence is reopened."""

    def __init__(self, company_id: str, known: Known, fiscal, source=None, raw: bytes | None = None, documents=(),
                 known_values: dict | None = None, *, open_discovery: bool = False):
        self.company_id, self.known, self.fiscal = company_id, known, fiscal
        self.known_values = known_values or {}
        self.source, self.raw, self.documents = source, raw, tuple(documents)
        self.open_discovery = open_discovery

    def _group_of(self, block: Block, scope: list[str] = ()) -> str | None:
        """The known group whose section this is and whose known labels it prints (most of them; a tie goes to the group
        whose section names the block's total row). An operating-statistics section is never a currency group's, and a
        block printed under scope or basis words (discontinued, external, as restated, ...) is a known group's only when
        the group's own section and caption state them too."""
        if _OPERATING.search(block.section):
            return None
        labels = {normalized(block.label(row)) for row in block.rows}
        total, here = normalized(block.label(block.total)), normalized(block.section)
        best, score = None, 0
        for group, lines in sorted(self.known.groups().items()):
            sections = {normalized(line.section) for line in lines if line.section}
            if sections and here and here not in sections:
                continue
            if set(scope) - set(scope_words(*(f"{line.section} {line.caption}" for line in lines))):
                continue
            labelled = self.known.labelled(group)
            hits = len(labels & set(labelled))
            if not hits or not self._prints_known(block, labelled):
                continue
            named = any(section.rstrip(":") and section.rstrip(":") in total for section in sections) or here in sections
            if hits * 2 + named > score:
                best, score = group, hits * 2 + named
        return best

    def _prints_known(self, block: Block, labelled: dict) -> bool:
        column = block.current
        scale = block.table.declared_scale() or 1.0
        for row in block.rows:
            line = labelled.get(normalized(block.label(row)))
            known = self.known_values.get((line.group_key, line.kpi_key)) if line else None
            if known is not None and _amount(block.table.cell(row, column.index) or "", scale) != Decimal(str(known)):
                return False
        return True

    def discover(self, document: Document) -> tuple[list[Discovery], dict[tuple[str, str], list[Reading]]]:
        """(discoveries, carried): carried holds the known lines' table readings this document gives (the refresh's)."""
        self._document = document
        self._reopened_doc = None
        if self.source is not None and self.raw is not None and self.source.matches(self.raw):
            from ..documents.document import parse_document
            try:
                self._reopened_doc = parse_document(self.raw, document.source_url)
            except (ValueError, TypeError):
                self._reopened_doc = None
        found: dict[tuple, Discovery] = {}
        carried: dict[tuple[str, str], list[Reading]] = {}
        ended: dict[str, tuple[set, set, Block]] = {}
        for table in document.tables.values():
            for block in blocks(table, open_discovery=self.open_discovery):
                scope, total = block_scope(block), total_scope(block.label(block.total))
                group = self._group_of(block, scope)
                known = self.known.labelled(group) if group else {}
                operating = bool(_OPERATING.search(block.section))
                is_revenue = bool(_REVENUE_TOTAL.search(block.label(block.total)))
                if not self.open_discovery and group is None and not operating and not is_revenue:
                    continue
                target_rows = block.rows + ([block.total] if operating and block.total not in block.rows else [])
                for row in target_rows:
                    label = block.label(row)
                    line = known.get(normalized(label))
                    readings = self._readings(block, row, operating)
                    if not readings:
                        continue
                    if line is not None:
                        carried.setdefault((line.group_key, line.kpi_key), []).extend(readings)
                        continue
                    key = group or ("table:" + slug(block.section or table.context[-80:]) + "~" + slug(total)
                                    + ("~" + "_".join(scope) if scope else ""))
                    signature = {"source": "table", "group": key, "section": normalized(block.section), "row": normalized(label),
                                 "total": total}
                    if scope:
                        signature["scope"] = scope
                    mark = (key, signature["section"], signature["row"], total, tuple(scope))
                    discovery = found.get(mark)
                    if discovery is None:
                        if operating:
                            meas = "operating_statistic"
                            ent = self._entity(group)
                            cls_status, uncls_reason = "classified", None
                        elif group is not None:
                            meas = self._measure(group)
                            ent = self._entity(group)
                            cls_status = "classified" if meas else "unclassified"
                            uncls_reason = None if meas else "unmapped_table_measure"
                        elif is_revenue:
                            meas = self._measure(group) or "revenue"
                            ent = self._entity(group)
                            cls_status = "classified" if meas else "unclassified"
                            uncls_reason = None if meas else "unmapped_table_measure"
                        else:
                            meas = None
                            ent = None
                            cls_status, uncls_reason = "unclassified", "unmapped_table_measure"
                        first_r = readings[0]
                        discovery = found[mark] = Discovery(
                            "new_table_metric", self.company_id, signature, re.sub(r"\(\w\)$", "", label).strip(), key,
                            meas, ent, self.source.document_ref if self.source else None,
                            detail={"table": table.id, "section": block.section, "total_row": block.label(block.total)},
                            unit=first_r.unit if self.open_discovery else None,
                            unit_descriptor=first_r.unit_descriptor if self.open_discovery else None,
                            classification_status=cls_status if self.open_discovery else None,
                            unclassified_reason=uncls_reason if self.open_discovery else None)
                        if operating and not self.open_discovery:
                            discovery.status = "unsupported"
                            discovery.reasons.append("an operating statistic (a count or an average, not a currency amount): "
                                                     "it needs its own definition before it can be established")
                    _merge(discovery, readings)
                if group is not None:
                    _lines, printed, _ = ended.setdefault(group, ([l for l in self.known.groups()[group] if not l.retired], set(), block))
                    printed |= {normalized(block.label(row)) for row in block.rows}
        changes = []
        for group, (lines, printed, block) in sorted(ended.items()):
            # A known line no block of its group prints under any of its labels.
            gone = sorted(normalized(line.labels[0]) for line in lines
                          if line.labels and not {normalized(name) for name in line.labels} & printed)
            added = sorted(d.signature["row"] for d in found.values() if d.group_key == group)
            if gone:
                changes.append(Discovery("reporting_change", self.company_id,
                                         {"source": "table", "group": group, "change": "structure", "ended": gone, "added": added},
                                         f"{group}: {', '.join(gone)} no longer printed", group,
                                         document_ref=self.source.document_ref if self.source else None,
                                         detail={"ended": gone, "added": added, "section": block.section}))
        return list(found.values()) + changes, carried

    def _measure(self, group: str | None) -> str | None:
        from .xbrl import REVENUE, measure_of
        lines = [line for line in self.known.groups().get(group or "", []) if line.concepts]
        if lines:
            concept = lines[0].concepts[0]
            known_profit = {concept} if (not self.open_discovery and concept not in REVENUE) else ()
            return measure_of(concept, profit_concepts=known_profit)
        return None if self.open_discovery else "revenue"

    def _entity(self, group: str | None) -> str | None:
        from .xbrl import ENTITY_KINDS
        lines = [line for line in self.known.groups().get(group or "", []) if line.members]
        axes = [axis for axis, _ in lines[0].members] if lines else []
        found = next((ENTITY_KINDS[axis] for axis in axes if axis in ENTITY_KINDS), None)
        return found if found is not None else (None if self.open_discovery else "business")

    def _readings(self, block: Block, row: int, operating: bool = False) -> list[Reading]:
        """Each period column's figure. In `open_discovery=True` mode, preserves percentages (`%`), `bps`, and ratios
        (`x`) with typed `unit_descriptor`, plus instant/`6M`/`9M`/stub periods."""
        table, out = block.table, []
        scale = 1.0 if operating else (table.declared_scale() or 1.0)
        for column in block.columns:
            cell = table.cell(row, column.index)
            if cell is None:
                continue
            if self.open_discovery:
                typed = _typed_cell(cell, scale, operating)
                if typed is None:
                    continue
                value, unit, currency, unit_desc = typed
            else:
                if not is_figure(cell):
                    continue
                value = _amount(cell, scale)
                if value is None:
                    continue
                unit, currency, unit_desc = None, None, None
            evidence = table_evidence(self._document, table.id, row, column.index, self.source, self.raw,
                                      _reopened_doc=getattr(self, "_reopened_doc", None)) \
                if self.source is not None else None
            if column.instant:
                try:
                    year, period = self.fiscal(column.end, 0)
                except TypeError:
                    year, period = self.fiscal(column.end, 3)
                pcls = "instant_point"
            elif column.months == 6:
                year, _ = self.fiscal(column.end, 6)
                period, pcls = "H1", "standard_half"
            elif column.months == 9:
                year, _ = self.fiscal(column.end, 9)
                period, pcls = "9M", "standard_nine_months"
            elif column.months == -1:
                year, _ = self.fiscal(column.end, 3)
                period, pcls = "STUB", "stub_period"
            else:
                year, period = self.fiscal(column.end, column.months)
                pcls = "standard_year" if column.months == 12 else "standard_quarter"
            out.append(Reading(
                year, period, column.end.isoformat(), _whole(value), (evidence,) if evidence else (),
                self.documents, "current" if column == block.current else "comparative",
                self.source.disclosed_at if self.source else None,
                unit=unit, unit_descriptor=unit_desc, currency=currency,
                period_classification=pcls if self.open_discovery else None))
        return out


def _whole(value: Decimal):
    return int(value) if value == value.to_integral_value() else value.normalize()


def _merge(discovery: Discovery, readings: list[Reading]) -> None:
    """Another printing of a period already read (the notes and the MD&A print the same row) adds its evidence to the
    period's reading; a new period is another reading. Different figures for one period are kept apart and hold the
    discovery (never one chosen by value)."""
    for reading in readings:
        same = [r for r in discovery.readings if (r.fiscal_year, r.fiscal_period) == (reading.fiscal_year, reading.fiscal_period)]
        if not same:
            discovery.readings.append(reading)
        elif same[0].value == reading.value:
            same[0].evidence = tuple(same[0].evidence) + tuple(e for e in reading.evidence if e not in same[0].evidence)
        elif "conflicting printings" not in " ".join(discovery.reasons):
            discovery.status = "held"
            discovery.reasons.append(f"conflicting printings for {reading.fiscal_year}-{reading.fiscal_period}: "
                                     f"{same[0].value} and {reading.value}")
