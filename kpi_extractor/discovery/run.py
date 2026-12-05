"""One filing, two independent activities (Phase 3 §9, P3-12): the refresh of the known lines and the discovery of what is
not known. Discovery never waits for a refresh failure: both read the same filing, and a filing where every known line
refreshes may still carry a new member, row or metric.

`Filing` opens a public filing from the local source cache (QUOTIVA_SOURCES: `<cik>/<accession>/…` or
`discovery/<cik>/<accession>/…`): its primary document's exact bytes and registration (contract v2 §2), its parsed
document, and — from the full submission — its XBRL facts and the labels its own label linkbase gives. Nothing fetches.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from functools import cached_property
from pathlib import Path

from ..documents.document import Document, parse_document
from ..evals.local_paths import sources_dir
from ..owner.resolve import ONE, Fact, facts_of, resolve_xbrl
from ..owner.sources import XbrlSource
from ..sources.base import FilingRef
from ..sources.documents import SourceDocument
from .model import Discovery, Known, Reading
from .sentences import metric_sentences, reorganization_statements
from .tables import TableDiscovery
from .xbrl import XbrlDiscovery, XbrlResult, exact


def cached(cik: str, accession: str, name: str) -> Path | None:
    root = sources_dir()
    for base in (root / str(cik) / accession, root / "discovery" / str(cik) / accession):
        if (base / name).exists():
            return base / name
    return None


@dataclass
class Filing:
    company_id: str
    cik: str
    accession: str
    document: str
    form: str
    document_type: str
    period_end: date | None
    accepted: str                      # EDGAR acceptance time, ISO with Z ("2026-08-05T11:07:49Z")
    fiscal: object = None              # (end, months) -> (fiscal year, fiscal period)

    @property
    def url(self) -> str:
        return f"https://www.sec.gov/Archives/edgar/data/{int(self.cik)}/{self.accession.replace('-', '')}/{self.document}"

    @cached_property
    def raw(self) -> bytes:
        path = cached(self.cik, self.accession, self.document)
        if path is None:
            raise FileNotFoundError(f"{self.accession}/{self.document} is not in the source cache")
        return path.read_bytes()

    @cached_property
    def registration(self) -> SourceDocument:
        return SourceDocument.from_bytes(self.raw, company_id=self.company_id, cik=self.cik, document=self.document,
                                         document_type=self.document_type, url=self.url, capture="download",
                                         accession=self.accession, form=self.form, disclosed_at=self.accepted,
                                         disclosed_precision="second", disclosed_basis="edgar_acceptance")

    @property
    def disclosed_at(self) -> str:
        return self.accepted

    @cached_property
    def parsed(self) -> Document:
        document = parse_document(self.raw, self.url)
        document.set_period(self.period_end)
        return document

    @cached_property
    def _xbrl(self):
        from ..evals.native_drive import LocalSource
        path = cached(self.cik, self.accession, f"{self.accession}.txt")
        if path is None:
            return None
        ref = FilingRef(self.accession, self.form, self.period_end, "periodic_report", self.url, self.period_end)
        return LocalSource(submissions={self.accession: path.read_bytes()}).tagged_facts(ref)

    @cached_property
    def facts(self) -> list[Fact]:
        return facts_of(self._xbrl.facts.to_dataframe()) if self._xbrl is not None else []

    def label(self, member: str) -> str | None:
        """The filing's own label for a member local name (its label linkbase; terse label first)."""
        from ..xbrl.labels import official_labels
        catalog = getattr(self._xbrl, "element_catalog", None) or {}
        key = next((name for name in catalog if name.endswith("_" + member) and name.split("_", 1)[1] == member), None)
        return official_labels(catalog)(key.replace("_", ":", 1)) if key else None

    def fact_evidence(self, fact: Fact):
        """XBRL evidence for a fact: located in the inline document by its frame row and confirmed there, reopened in the
        registered bytes."""
        from ..xbrl.evidence import confirm_in_document, fact_from_frame_row, xbrl_evidence
        if fact.row is None:
            return (), ()
        candidate = fact_from_frame_row(fact.row)
        confirmed = confirm_in_document(candidate, self.raw) if candidate else None
        if confirmed is None:
            return (), ()
        return (xbrl_evidence(confirmed, self.registration, self.raw),), (self.registration.payload(),)


@dataclass
class FilingOutcome:
    refreshed: dict[tuple[str, str], object] = field(default_factory=dict)   # known line -> value read
    not_refreshed: dict[tuple[str, str], str] = field(default_factory=dict)  # known line -> why not
    xbrl: XbrlResult | None = None
    discoveries: list[Discovery] = field(default_factory=list)
    statements: list = field(default_factory=list)


def refresh_known(known: Known, facts: list[Fact], end: date, duration: str, held: dict | None = None) -> tuple[dict, dict]:
    """The refresh of the known XBRL lines, as the owner refresh reads them (owner/resolve.resolve_xbrl): one fact for
    each line's concepts and exact members. A line discovery holds (its member relabeled) is not read."""
    read, missing, held = {}, {}, held or {}
    for line in known.xbrl_lines():
        key = (line.group_key, line.kpi_key)
        if line.retired:
            continue
        if key in held:
            missing[key] = "held: " + held[key]
            continue
        got = resolve_xbrl(facts, XbrlSource(concepts=list(line.concepts), members=line.member_map, ignore=list(line.ignore)),
                           end, duration)
        if got.status == ONE:
            read[key] = exact(got.value)
        else:
            missing[key] = got.status
    return read, missing


def process_filing(filing: Filing, known: Known, *, tables: bool = True, sentences: bool = True) -> FilingOutcome:
    """Refresh and discovery over one filing, independently: the refresh reads the known lines; discovery reads XBRL,
    tables and sentences whatever the refresh found."""
    outcome = FilingOutcome()
    duration = "fy" if filing.form.upper().startswith(("10-K", "20-F", "40-F")) else "quarter"
    # Discovery (it never looks at the refresh's result).
    if filing.facts:
        outcome.xbrl = XbrlDiscovery(filing.company_id, known, filing.label, filing.fiscal, filing.fact_evidence).discover(
            filing.facts, filing.period_end, duration, filing.registration.document_ref)
        outcome.discoveries += outcome.xbrl.discoveries
    if tables:
        values = refresh_known(known, filing.facts, filing.period_end, duration)[0] if filing.facts else {}
        found, _carried = TableDiscovery(filing.company_id, known, filing.fiscal, filing.registration, filing.raw,
                                         (filing.registration.payload(),), values).discover(filing.parsed)
        reconciling = outcome.xbrl.consolidating if outcome.xbrl else set()
        for discovery in found:
            current = next((r for r in discovery.readings if r.role == "current"), None)
            if discovery.kind == "new_table_metric" and current and (current.period_end, current.value) in reconciling:
                discovery.status = "held"
                discovery.reasons.append("its cell is tagged as a consolidation item (corporate, eliminations): a "
                                         "reconciling line, not a line of the breakdown")
        if outcome.xbrl:
            attach_printings(outcome.xbrl.discoveries, filing)
        outcome.discoveries += found
    if sentences:
        outcome.statements = reorganization_statements(filing.parsed)
        outcome.discoveries += metric_sentences(filing.parsed, filing.company_id, filing.fiscal, source=filing.registration,
                                                raw=filing.raw, documents=(filing.registration.payload(),))
    # The refresh of the known lines (held only where discovery found the member's own label changed).
    outcome.refreshed, outcome.not_refreshed = refresh_known(known, filing.facts, filing.period_end, duration,
                                                             outcome.xbrl.held if outcome.xbrl else {})
    return outcome


def attach_printings(discoveries: list[Discovery], filing: Filing) -> None:
    """Each XBRL discovery's printing: the table row with its label whose period cell prints the fact's figure at the
    table's scale (the cell the inline tag sits in), as reopenable table evidence beside the XBRL record."""
    from ..readers.table_evidence import table_evidence
    from .model import normalized
    from .tables import _amount, column_periods
    from decimal import Decimal
    rows = []
    for table in filing.parsed.tables.values():
        columns = column_periods(table)
        if not columns:
            continue
        structure = table.structure()
        for row in range(structure.header_rows, len(table.rows)):
            rows.append((table, row, normalized(structure.cell(row, 1).row_label), columns))
    for discovery in discoveries:
        if discovery.kind != "new_member":
            continue
        for reading in discovery.readings:
            for table, row, label, columns in rows:
                if label != normalized(discovery.label):
                    continue
                column = next((c for c in columns if c.end.isoformat() == reading.period_end and c.months == 3), None)
                cell = table.cell(row, column.index) if column else None
                if cell and _amount(cell, table.declared_scale() or 1.0) == Decimal(str(reading.value)):
                    record = table_evidence(filing.parsed, table.id, row, column.index, filing.registration, filing.raw)
                    reading.evidence = tuple(reading.evidence) + (record,)
                    break


def readings_by_period(discovery: Discovery) -> dict[tuple[str, str], Reading]:
    return {(r.fiscal_year, r.fiscal_period): r for r in discovery.readings}
