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
from ..readers.table_evidence import table_evidence
from .equivalence import scope_words, total_scope
from .model import Discovery, Known, Reading, normalized, slug

_MONTHS = {name: index + 1 for index, name in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"])}
_MONTH_DAY = re.compile(r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})\b", re.I)
_YEAR = re.compile(r"\b((?:19|20)\d{2})\b")
_SPANS = ((re.compile(r"\bthree months\b|\bquarter ended\b|\bthirteen weeks\b", re.I), 3),
          (re.compile(r"\bsix months\b|\btwenty-six weeks\b", re.I), 6), (re.compile(r"\bnine months\b", re.I), 9),
          (re.compile(r"\btwelve months\b|\byears? ended\b|\bfiscal year\b|\bfifty-two weeks\b", re.I), 12))
_TOTAL = re.compile(r"^total\b", re.I)
_REVENUE_TOTAL = re.compile(r"^(?!.*\b(?:costs?|expenses?)\b).*\b(revenues?|sales)\b", re.I)


@dataclass(frozen=True)
class Column:
    index: int
    end: date
    months: int


def column_periods(table: Table) -> list[Column]:
    """The columns whose header levels name one period: a month and day with a year (in one level or across them) and a
    span ("Three Months Ended", "Year Ended"). A column headed by a year alone takes the month, day and span of the
    heading to its left that spans it as printed ("Three Months Ended June 30," over "2026 | 2025"). A column whose
    header names no year ("$ Change", "% Change") has none."""
    structure = table.structure()
    first = structure.header_rows
    if first >= len(table.rows):
        return []
    out, left = [], None
    # A heading printed in the label column over the year columns ("Year Ended June 30," | 2026 | 2025 | 2024).
    stub = " ".join(row[0] for row in table.rows[:first] if row and row[0])
    stub_day = _MONTH_DAY.search(stub)
    stub_span = next((span for pattern, span in _SPANS if pattern.search(stub)), None)
    for col in range(1, max(len(row) for row in table.rows)):
        header = " ".join(structure.cell(first, col).column_header) if col < len(table.rows[first]) else ""
        day, years = _MONTH_DAY.search(header), _YEAR.findall(header)
        months = next((span for pattern, span in _SPANS if pattern.search(header)), None)
        if years and not day and months is None and left is None and stub_day and stub_span:
            day, months = stub_day, stub_span
        if day and months:
            left = (day, months)
        elif years and not day and months is None and left is not None:
            day, months = left
        else:
            left = None if not header.strip() or not years else left
        if not day or len(set(years)) != 1 or months is None:
            continue
        try:
            column = Column(col, date(int(years[0]), _MONTHS[day.group(1).lower()], int(day.group(2))), months)
        except ValueError:
            continue
        # A period headed twice is an amount and its share beside it ("$ 46,063 | 48 %"): the amount comes first.
        if not any((c.end, c.months) == (column.end, column.months) for c in out):
            out.append(column)
    return out


def _amount(cell: str, scale: float) -> Decimal | None:
    parsed = parse_number(cell)
    if parsed is None or parsed.percent:
        return None
    return Decimal(str(parsed.value)) * Decimal(str(scale))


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


def blocks(table: Table) -> list[Block]:
    """The breakdown blocks of a table (see the module's rule), in table order. In an operating-statistics section
    (payers, subscribers, an average per payer) a "Total" row closes the block without the sum (averages do not add)."""
    columns = [c for c in column_periods(table) if c.months in (3, 12)]
    if not columns:
        return []
    structure, current = table.structure(), columns[0]
    out, section, members = [], "", []
    for row in range(structure.header_rows, len(table.rows)):
        cells = table.rows[row]
        label = cells[0] if cells else ""
        if not (current.index < len(cells) and is_figure(cells[current.index])):
            if (heading := _heading(cells)) or not members:
                section, members = heading or section, []
            continue
        if _TOTAL.match(label) and members:
            values = [parse_number(table.rows[m][current.index]) for m in members]
            total = parse_number(cells[current.index])
            labels = [table.rows[m][0] if table.rows[m] else "" for m in members]
            additive = total is not None and all(v is not None for v in values) and \
                sum(Decimal(str(v.value)) for v in values) == Decimal(str(total.value))
            if (additive or _OPERATING.search(section)) and not any(_TOTAL.match(text) for text in labels):
                out.append(Block(table, section, list(members), row, columns))
            members = []
            continue
        members.append(row)
    return out


class TableDiscovery:
    """Table discovery over one document against the known structure. `fiscal(end, months)` names a period; `source` and
    `raw` are the document's registration and bytes, so each cell's evidence is reopened."""

    def __init__(self, company_id: str, known: Known, fiscal, source=None, raw: bytes | None = None, documents=(),
                 known_values: dict | None = None):
        self.company_id, self.known, self.fiscal = company_id, known, fiscal
        # The known lines' figures this filing tags for its own period (the refresh's): a block is a known group's table
        # only if the known rows it prints carry those figures.
        self.known_values = known_values or {}
        self.source, self.raw, self.documents = source, raw, tuple(documents)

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
        found: dict[tuple, Discovery] = {}
        carried: dict[tuple[str, str], list[Reading]] = {}
        ended: dict[str, tuple[set, set, Block]] = {}
        for table in document.tables.values():
            for block in blocks(table):
                scope, total = block_scope(block), total_scope(block.label(block.total))
                group = self._group_of(block, scope)
                known = self.known.labelled(group) if group else {}
                operating = bool(_OPERATING.search(block.section))
                if group is None and not operating and not _REVENUE_TOTAL.search(block.label(block.total)):
                    continue
                # An operating-statistics block's total is a figure of its own (total payers), kept visible too.
                for row in block.rows + ([block.total] if operating else []):
                    label = block.label(row)
                    line = known.get(normalized(label))
                    readings = self._readings(block, row, operating)
                    if line is not None:
                        carried.setdefault((line.group_key, line.kpi_key), []).extend(readings)
                        continue
                    # The block's scope is part of what the row is (§5.2): its total row and the scope and basis words
                    # over it. A row printed under another total or other scope words is another candidate, and a new
                    # table's rows form a group only with the rows of blocks of the same section, total and scope.
                    key = group or ("table:" + slug(block.section or table.context[-80:]) + "~" + slug(total)
                                    + ("~" + "_".join(scope) if scope else ""))
                    signature = {"source": "table", "group": key, "section": normalized(block.section), "row": normalized(label),
                                 "total": total}
                    if scope:
                        signature["scope"] = scope
                    mark = (key, signature["section"], signature["row"], total, tuple(scope))
                    discovery = found.get(mark)
                    if discovery is None:
                        discovery = found[mark] = Discovery(
                            "new_table_metric", self.company_id, signature, re.sub(r"\(\w\)$", "", label).strip(), key,
                            "operating_statistic" if operating else self._measure(group), self._entity(group),
                            self.source.document_ref if self.source else None,
                            detail={"table": table.id, "section": block.section, "total_row": block.label(block.total)})
                        if operating:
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

    def _measure(self, group: str | None) -> str:
        from .xbrl import measure_of
        lines = [line for line in self.known.groups().get(group or "", []) if line.concepts]
        return measure_of(lines[0].concepts[0]) if lines else "revenue"

    def _entity(self, group: str | None) -> str:
        from .xbrl import ENTITY_KINDS
        lines = [line for line in self.known.groups().get(group or "", []) if line.members]
        axes = [axis for axis, _ in lines[0].members] if lines else []
        return next((ENTITY_KINDS[axis] for axis in axes if axis in ENTITY_KINDS), "business")

    def _readings(self, block: Block, row: int, operating: bool = False) -> list[Reading]:
        """Each period column's figure. An operating statistic is read as printed: the table's amount scale ("In
        thousands, except RPP") is not applied to a count or an average until its definition says how."""
        table, out = block.table, []
        scale = 1.0 if operating else (table.declared_scale() or 1.0)
        for column in block.columns:
            cell = table.cell(row, column.index)
            if cell is None or not is_figure(cell):
                continue
            value = _amount(cell, scale)
            if value is None:
                continue
            evidence = table_evidence(self._document, table.id, row, column.index, self.source, self.raw) \
                if self.source is not None else None
            year, period = self.fiscal(column.end, column.months)
            out.append(Reading(year, period, column.end.isoformat(), _whole(value), (evidence,) if evidence else (),
                               self.documents, "current" if column == block.current else "comparative",
                               self.source.disclosed_at if self.source else None))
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
