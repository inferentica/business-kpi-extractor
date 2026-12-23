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

    @cached_property
    def inline_cells(self) -> dict:
        """Where each inline XBRL fact's elements sit in the document's tables (equivalence.inline_cells)."""
        from .equivalence import inline_cells
        return inline_cells(self.raw, self.registration.document_ref)

    @cached_property
    def _inline_doc(self):
        """Parsed Inline XBRL document cached once per filing so per-fact reopening is O(1) instead of O(bytes)."""
        from ..xbrl.evidence import _open
        return _open(self.raw)

    def fact_evidence(self, fact: Fact):
        """XBRL evidence for a fact: located in the inline document by its frame row and confirmed there, reopened in the
        registered bytes."""
        from ..xbrl.evidence import confirm_in_document, fact_from_frame_row, xbrl_evidence
        if fact.row is None:
            return (), ()
        candidate = fact_from_frame_row(fact.row)
        confirmed = confirm_in_document(candidate, self.raw, _document=self._inline_doc) if candidate else None
        if confirmed is None:
            return (), ()
        return (xbrl_evidence(confirmed, self.registration, self.raw, _document=self._inline_doc),), (self.registration.payload(),)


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


def _consolidating_cells(filing: Filing) -> set:
    """Positive inline/locator proof for reconciling facts (`ConsolidationItemsAxis` beyond OperatingSegmentsMember)."""
    from .xbrl import CONSOLIDATING_AXES
    cells = filing.inline_cells
    if not cells:
        return set()
    out = set()
    for fact in filing.facts:
        dims = {a: m for a, m in fact.dims}
        if not (set(dims) & CONSOLIDATING_AXES):
            continue
        if not any(m != "OperatingSegmentsMember" for a, m in dims.items() if a in CONSOLIDATING_AXES):
            continue
        evs, _ = filing.fact_evidence(fact)
        for ev in evs:
            loc = ev.payload().get("locator") or {}
            concept = str(loc.get("concept") or "").split(":")[-1]
            for cell in cells.get((concept, loc.get("context_ref"), loc.get("unit_ref")), ()):
                out.add(cell)
    return out


def process_filing(filing: Filing, known: Known, *, tables: bool = True, sentences: bool = True,
                   open_discovery: bool = False) -> FilingOutcome:
    """Refresh and discovery over one filing, independently: the refresh reads the known lines; discovery reads XBRL,
    tables and sentences whatever the refresh found. Equal numbers never hold a row as consolidating; only positive
    inline/locator proof does."""
    from .equivalence import _table_cells
    outcome = FilingOutcome()
    duration = "fy" if filing.form.upper().startswith(("10-K", "20-F", "40-F")) else "quarter"
    if filing.facts:
        outcome.xbrl = XbrlDiscovery(filing.company_id, known, filing.label, filing.fiscal, filing.fact_evidence,
                                     open_discovery=open_discovery).discover(
            filing.facts, filing.period_end, duration, filing.registration.document_ref)
        outcome.discoveries += outcome.xbrl.discoveries
        locate_printings(outcome.xbrl.discoveries, filing)
    if tables:
        values = refresh_known(known, filing.facts, filing.period_end, duration)[0] if filing.facts else {}
        found, _carried = TableDiscovery(filing.company_id, known, filing.fiscal, filing.registration, filing.raw,
                                         (filing.registration.payload(),), values,
                                         open_discovery=open_discovery).discover(filing.parsed)
        cons_cells = _consolidating_cells(filing) if (outcome.xbrl and outcome.xbrl.consolidating) else set()
        for discovery in found:
            current = next((r for r in discovery.readings if r.role == "current"), None)
            if discovery.kind == "new_table_metric" and current and cons_cells and (_table_cells(current) & cons_cells):
                discovery.status = "held"
                discovery.reasons.append("its cell is tagged as a consolidation item (corporate, eliminations): a "
                                         "reconciling line, not a line of the breakdown")
        if outcome.xbrl:
            attach_printings(outcome.xbrl.discoveries, filing)
        outcome.discoveries += found
    if sentences:
        outcome.statements = reorganization_statements(filing.parsed)
        outcome.discoveries += metric_sentences(filing.parsed, filing.company_id, filing.fiscal, source=filing.registration,
                                                raw=filing.raw, documents=(filing.registration.payload(),),
                                                include_static=open_discovery)
    # The refresh of the known lines (held only where discovery found the member's own label changed).
    outcome.refreshed, outcome.not_refreshed = refresh_known(known, filing.facts, filing.period_end, duration,
                                                             outcome.xbrl.held if outcome.xbrl else {})
    return outcome


def locate_printings(discoveries: list[Discovery], filing: Filing) -> None:
    """Each XBRL reading's printed cells: the table cells its fact's inline elements sit in (equivalence.locate) — the
    positive evidence that a table reading is the same printed figure."""
    from .equivalence import locate
    cells = filing.inline_cells
    for discovery in discoveries:
        for reading in discovery.readings:
            reading.located = locate(reading, cells)


def attach_printings(discoveries: list[Discovery], filing: Filing) -> None:
    """Each XBRL discovery's printing, as reopenable table evidence beside the XBRL record: the table cell its fact's
    inline element sits in (`Reading.located`), whatever the row is labelled. A table row whose label, period and figure
    only agree with the fact is not its printing and is never attached."""
    from ..readers.table_evidence import table_evidence
    url = getattr(filing, "url", None) or getattr(filing.parsed, "source_url", "")
    reopened = parse_document(filing.raw, url)
    for discovery in discoveries:
        if discovery.kind != "new_member":
            continue
        for reading in discovery.readings:
            for cell in reading.located:
                if cell.document_ref != filing.registration.document_ref or cell.table not in filing.parsed.tables:
                    continue
                try:
                    record = table_evidence(filing.parsed, cell.table, cell.row, cell.col, filing.registration, filing.raw,
                                            _reopened_doc=reopened)
                except ValueError:
                    continue
                if record.completeness == "reproducible" and record not in reading.evidence:
                    reading.evidence = tuple(reading.evidence) + (record,)


def readings_by_period(discovery: Discovery) -> dict[tuple[str, str], Reading]:
    return {(r.fiscal_year, r.fiscal_period): r for r in discovery.readings}
