"""The pipeline's way to L5 (contract v2), switched off unless `L5_PUBLISH_ENABLED` is "true" or "1" in the runner's
environment. It is never set in production; with it unset this step reads, builds and sends nothing, and the v1 `store`
path is the only writer, unchanged.

With it on, once per run the control plane's read-only `l5_slots` says what the log serves for the run's companies
(ops/slots.py). After a successful v1 store, the readings that carry v2 evidence (`EvidencedReading`: the stored row,
its typed evidence and the registrations of the documents it cites) and the run's derived rows (`DerivedReading`,
steps/publish_derived.py) become one publication request per filing, in filing order, each sent as the control plane's
`publish` operation:
- a slot that serves nothing gets a PUBLISH (a withdrawn one, `republish`), under the period's default basis and the
  series' definition; a series the log already holds continues only on an owner mapping naming it or its XBRL identity
  (contract v2 section 8.2), otherwise the reading is held (`continuity_unestablished`);
- a slot already serving the same figure gets the evidence alone, but only the records whose continuity the extractor
  can state (`xbrl_fact`, `mapping`); equal numbers alone never attach (`attachment_unestablished`);
- a slot serving a different figure is held for review: the extractor never corrects a served figure on its own;
- a reading whose evidence is partial, or that the backend's evidence rules would refuse (printed value, currency and
  measure: contract v2 sections 5 and 8.3), is held alone before the request is built, so it never refuses its batch.
Every reading gets a structured outcome (`Outcome`: filing, slot, extraction path, decision `published`,
`evidence_added`, `held`, `refused` or `v1_only`, reason), logged when it is not a publication; `coverage_summary`
counts them per path. A request this side or the control plane refuses is reported, never retried with other content,
and never fails the v1 run.
"""
from __future__ import annotations

import os
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace

from ..evidence import Evidence
from ..ops.control import ControlError
from ..ops.publication import Observation, PublicationBuildError, PublicationRequest, publish_payload
from ..ops.slots import SlotBook

FLAG = "L5_PUBLISH_ENABLED"
DECISIONS = ("published", "evidence_added", "held", "refused", "v1_only")


def publish_enabled(env=None) -> bool:
    """The backend's rule (business-kpi-workflow `publishEnabled`): only "true" or "1" switch it on."""
    return (os.environ if env is None else env).get(FLAG) in ("true", "1")


@dataclass(frozen=True)
class EvidencedReading:
    """A stored figure with its v2 evidence: what a reader hands the pipeline beside the v1 row it stores. The slot's
    basis, definition and head come from `l5_slots` unless given. `role` "supporting" marks a calculation input that is
    never served (contract v2 section 8.1: a fourth quarter's nine months, a chart's printed share or total)."""
    row: dict                          # the v1 value row as `store` wrote it (a supporting input's own row)
    evidence: tuple[Evidence, ...]
    company_id: str | None = None
    definition_ref: str | None = None
    basis_ref: str | None = None
    documents: tuple[dict, ...] = ()   # registrations (evidence contract section 2) of the documents the evidence cites
    predecessor_event_id: str | None = None
    reason_code: str = "first_disclosure"
    path: str = ""                     # the extraction path (`path_of`), for coverage
    role: str | None = None            # None (served) or "supporting"


@dataclass(frozen=True)
class Outcome:
    """What happened to one reading: never a success unless the decision says so."""
    filing: str
    slot: str                          # group.kpi.year.period
    path: str
    decision: str                      # published | evidence_added | held | refused | v1_only
    reason: str = ""                   # a code: continuity_unestablished, attachment_unestablished, ...
    detail: str = ""
    role: str = "served"
    evidence: str = "none"             # the reading's best evidence: reproducible | partial | none
    reopened: bool = False             # its reader reopened a record in the registered bytes
    in_request: bool = False           # the reading made it into a built request

    def record(self) -> dict:
        return asdict(self)


def _key(row: dict) -> tuple:
    return row["group_key"], row["kpi_key"], str(row["fiscal_year"]), row["fiscal_period"]


def slot_name(row: dict) -> str:
    return ".".join(_key(row))


def path_of(row: dict, owner: bool = False) -> str:
    """The extraction path class a v1 row was written by (Main Lane census classes): owner_* for the owner refresh, else
    the automated readers' (xbrl, ai_table, ai_quote, chart_share, the derived rules, hand_fill, the legacy release
    shapes)."""
    locator, method = row.get("locator") or {}, row.get("method")
    if owner or locator.get("source") == "owner_sources":
        if method == "derived" or "nine_months" in locator:
            return {"Q4": "owner_fy_less_9m", "H2": "owner_h2"}.get(row.get("fiscal_period"), "owner_derived")
        if locator.get("concept"):
            return "owner_xbrl"
        if locator.get("block") is not None and locator.get("quote"):
            return "owner_text"
        return "owner_table" if locator.get("table") is not None else "owner_other"
    if set(locator) == {"source"}:
        return "hand_fill"
    if method == "chart":
        return "chart_share" if "share" in locator else "chart"
    if method == "derived":
        return {"year less its first nine months": "fy_less_9m", "year less its quarters": "derived_q4_quarters",
                "sum of its quarters": "derived_fy_sum", "FY - H1": "derived_h2"}.get(locator.get("derived_as"),
                                                                                       "derived_other")
    for shape in ("release_table", "quarter_table", "quoted_row", "release_column"):
        if locator.get(shape):
            return shape
    if locator.get("concept"):
        return "xbrl_year_ago" if locator.get("year_ago") else "xbrl"
    if locator.get("table") is not None and isinstance(locator.get("row"), int):
        return "ai_table" if method == "ai" else "table"
    if locator.get("block") is not None and locator.get("quote"):
        return "ai_quote" if method == "ai" else "text"
    return "other"


def evidence_state(evidence) -> tuple[str, bool]:
    states = {e.completeness for e in evidence}
    best = "reproducible" if "reproducible" in states else "partial" if states else "none"
    return best, any(e.verification is not None for e in evidence)


def reason_of(problem: str) -> str:
    """A code for a refusal this side found in one reading's evidence."""
    text = problem.lower()
    if any(words in text for words in ("does not establish", "is not a ", "currency amount", "basis points")):
        return "currency_or_measure"
    if "at the printed scale" in text:
        return "printed_value"
    if "e-1" in text:
        return "evidence_partial"
    return "evidence_refused"


def _kept(row: dict, stored: dict | None) -> bool:
    if row.get("validation_status") != "verified":
        return False
    if stored is None:
        return True
    held = stored.get((row["group_key"], row["kpi_key"], row["fiscal_year"], row["fiscal_period"])) or stored.get(_key(row))
    return held is not None and held.get("validation_status") == "verified" and float(held["value"]) == float(row["value"])


# --- requests ----------------------------------------------------------------------------------------------------------

def _row_of(item) -> dict:
    return item if isinstance(item, dict) else item.row


def _filing_order(item: tuple[str, list]) -> tuple:
    return min(str(_row_of(entry).get("filed_at") or "") for entry in item[1]), item[0]


def publish_readings(control, readings: list[EvidencedReading], *, run_id: str, job: str, actor_ref: str = "extractor",
                     stored: dict | None = None, derived: list = (), company_id: str | None = None,
                     book: SlotBook | None = None, env=None, log=print, filing_currencies: dict | None = None,
                     owner: bool = False) -> list[dict]:
    """Sends the requests when the flag is on; returns what happened to each filing ([] when off, with no call made).
    Each filing's result carries `outcomes`: one `Outcome` record per reading. `derived` holds derived v1 rows (dicts) or
    `DerivedReading`s (steps/publish_derived.py). `filing_currencies` (accession: reporting currency) lets this side
    judge a bare "$" or "¥" as the backend will; an accession it does not list is left to the backend."""
    from .publish_derived import as_derived

    if not publish_enabled(env) or not (readings or derived):
        return []
    by_filing: dict[str, list] = defaultdict(list)
    left: list[Outcome] = []
    for item in [*readings, *(as_derived(entry, owner) for entry in derived)]:
        row = _row_of(item)
        if _kept(row, stored):
            by_filing[row.get("source_accession") or ""].append(item)
        else:
            state, reopened = evidence_state(getattr(item, "evidence", ()))
            left.append(Outcome(row.get("source_accession") or "", slot_name(row), item.path or path_of(row, owner),
                                "v1_only", "not_stored_verified", "v1 did not store this figure as verified with this value",
                                evidence=state, reopened=reopened))
    if not by_filing:
        return [_result("", "nothing", left, log)] if left else []
    book = book or SlotBook.load(control, company_id)
    company = company_id or book.company_id or next((r.company_id for r in readings if r.company_id), None)
    if company is None:
        log("L5 publish: the company's ID is not known, nothing sent")
        outcomes = [Outcome(filing, slot_name(_row_of(item)), item.path or path_of(_row_of(item), owner), "refused",
                            "company_unknown", "company_id unknown") for filing, items in by_filing.items() for item in items]
        return [{"filing": "", "status": "refused", "reason": "company_id unknown",
                 "outcomes": [o.record() for o in outcomes + left]}]
    results = [_publish_filing(control, book, company, filing, items, run_id, job, actor_ref, log, filing_currencies,
                               owner) for filing, items in sorted(by_filing.items(), key=_filing_order)]
    if left:
        results.append(_result("", "nothing", left, log))
    return results


def _result(filing: str, status: str, outcomes: list[Outcome], log, **extra) -> dict:
    for outcome in outcomes:
        if outcome.decision not in ("published", "evidence_added"):
            log(f"L5 publish: {outcome.filing or filing} {outcome.slot} ({outcome.path}) {outcome.decision}: "
                f"{outcome.reason}{': ' + outcome.detail if outcome.detail else ''}"[:400])
    skipped = [f"{o.slot}: {o.reason}: {o.detail}" for o in outcomes if o.decision not in ("published", "evidence_added")]
    return {"filing": filing, "status": status, "skipped": skipped, "outcomes": [o.record() for o in outcomes], **extra}


class Batch:
    """One filing's request as it is assembled, with each reading's provisional outcome."""

    def __init__(self, book: SlotBook, company: str, filing: str, request: PublicationRequest, owner: bool):
        self.book, self.company, self.filing, self.request, self.owner = book, company, filing, request, owner
        self.placed: dict[tuple, tuple] = {}       # slot key -> (ref, event, row, evidence) published by this request
        self.available: dict[str, tuple] = {}
        self.outcomes: list[Outcome] = []

    def outcome(self, item, decision: str, reason: str = "", detail: str = "", in_request: bool = False) -> None:
        row, evidence = _row_of(item), getattr(item, "evidence", ())
        state, reopened = evidence_state(evidence)
        self.outcomes.append(Outcome(self.filing, slot_name(row), item.path or path_of(row, self.owner), decision, reason,
                                     detail, getattr(item, "role", None) or "served", state, reopened, in_request))

    def observe(self, reading, decision, *, role=None, reason_code=None, evidence=None) -> tuple[str, str]:
        """Records the reading's observation and its PUBLISH; returns (ref, event)."""
        evidence = tuple(evidence or reading.evidence)
        # The records read at a continuing registry mapping's place cite it (the backend checks the exact mapping).
        evidence = self.book.cite_mapping(self.company, reading.row, evidence, getattr(decision, "continuity", None)) \
            if getattr(self, "book", None) is not None else evidence
        ref = self.record(reading, decision, role, evidence)
        reason = reason_code or (decision.reason_code if decision.reason_code != "first_disclosure"
                                 else getattr(reading, "reason_code", "first_disclosure"))
        event = self.request.publish(ref, predecessor_event_id=getattr(reading, "predecessor_event_id", None)
                                     or decision.predecessor_event_id, reason_code=reason,
                                     related_event_ids=decision.related_event_ids,
                                     continuity=getattr(decision, "continuity", None))
        self.placed[_key(reading.row) + ((role,) if role else ())] = (ref, event, reading.row, self._first(evidence))
        return ref, event

    def record(self, reading, decision, role, evidence) -> str:
        """The reading's observation (documents registered), with no event yet; returns its ref."""
        for document in getattr(reading, "documents", ()):
            self.request.register(document)
        row = reading.row
        # A contract-v2 observation without financial_period_id cannot carry an auto-inferred legacy-scalar
        # unit_descriptor (S0-C3 requires contract_version 3 + financial_period_id whenever unit_descriptor is sent).
        # Preserve non-scalar S1 unit descriptors (per_unit_financial, physical_quantity, etc.) so build() fails fast
        # rather than silently dropping S1-only unit semantics.
        unit_desc = row.get("unit_descriptor")
        if unit_desc is not None and not row.get("financial_period_id"):
            cat = unit_desc.get("category") if isinstance(unit_desc, dict) else getattr(unit_desc, "category", None)
            if cat in ("monetary_currency", "percentage", "discrete_count", "ratio_multiple"):
                row = {k: v for k, v in row.items() if k != "unit_descriptor"}
        ref = self.request.observe(Observation.from_row(
            row, company_id=self.company,
            definition_ref=getattr(reading, "definition_ref", None) or decision.definition_ref,
            basis_ref=getattr(reading, "basis_ref", None) or decision.basis_ref, evidence=evidence, role=role))
        first = self._first(evidence)
        self.available[ref] = (first.source_published_at, first.source_published_precision,
                               first.source_published_confidence, first.source_published_zone)
        return ref

    @staticmethod
    def _first(evidence):
        return next((e for e in evidence if e.completeness == "reproducible"), evidence[0])

    def problem(self, reading, decision, *, role=None, evidence=None) -> str | None:
        return self.request.problem_of(Observation.from_row(
            reading.row, company_id=self.company, definition_ref=decision.definition_ref or "def:probe",
            basis_ref=decision.basis_ref or "basis:probe", evidence=tuple(evidence or reading.evidence), role=role),
            getattr(reading, "documents", ()))

    def add(self, reading, decision) -> None:
        """The records whose continuity is stated join the served observation; each must print its served figure."""
        head = self.book.head(self.company, reading.row, decision.basis_ref) or {}
        probe = {**reading.row, "value": head.get("value", reading.row["value"])}
        added, problems = 0, []
        for evidence, continuity in decision.added:
            if problem := self.problem(EvidencedReading(probe, (evidence,), documents=reading.documents), decision):
                problems.append(problem)
                continue
            for document in reading.documents:
                self.request.register(document)
            self.request.add_evidence(decision.observation_id, evidence, continuity)
            added += 1
        if added:
            self.outcome(reading, "evidence_added", ",".join(sorted({c["basis"] for _, c in decision.added})),
                         in_request=True)
        else:
            self.outcome(reading, "held", reason_of(problems[0]) if problems else "attachment_unestablished",
                         problems[0] if problems else "")


def place_reading(batch: Batch, reading: EvidencedReading) -> None:
    """One read figure: published, its evidence added, held or left v1-only, with its outcome."""
    if not any(e.completeness == "reproducible" for e in reading.evidence):
        batch.outcome(reading, "v1_only", "evidence_partial", "no reproducible evidence: the reader could not reopen it "
                      "in the registered original bytes")
        return
    decision = batch.book.decide(batch.company, reading.row,
                                 tuple(e for e in reading.evidence if e.completeness == "reproducible"))
    if decision.action == "hold":
        batch.outcome(reading, "held", decision.reason, decision.why)
    elif decision.action == "add":
        batch.add(reading, decision)
    elif problem := batch.problem(reading, decision):
        batch.outcome(reading, "held", reason_of(problem), problem)
    else:
        batch.observe(reading, decision)
        batch.outcome(reading, "published", in_request=True)


def _publish_filing(control, book: SlotBook, company: str, filing: str, items: list, run_id: str, job: str,
                    actor_ref: str, log, currencies: dict | None, owner: bool) -> dict:
    from .publish_derived import place_derived

    batch = Batch(book, company, filing, PublicationRequest(run_id=run_id, job=job, filing=filing, actor_ref=actor_ref,
                                                            filing_currencies=currencies), owner)
    for reading in (item for item in items if isinstance(item, EvidencedReading)):
        place_reading(batch, reading)
    for item in (item for item in items if not isinstance(item, EvidencedReading)):
        place_derived(batch, item)
    try:
        built = batch.request.build()
    except PublicationBuildError as error:
        if "publishes nothing" in str(error):
            return _result(filing, "nothing", batch.outcomes, log)
        return _result(filing, "refused", _refused(batch.outcomes, "request_refused", str(error)), log, reason=str(error))
    try:
        answer = control.call("publish", **publish_payload(built))
    except ControlError as error:
        return _result(filing, "failed", _refused(batch.outcomes, "control_refused", str(error)[:300]), log,
                       operation_id=built["operation_id"], reason=str(error)[:300])
    book.record(built, answer, batch.available)
    return _result(filing, "sent", batch.outcomes, log, operation_id=built["operation_id"], answer=answer, request=built)


def _refused(outcomes: list[Outcome], reason: str, detail: str) -> list[Outcome]:
    return [replace(o, decision="refused", reason=reason, detail=detail) if o.in_request else o for o in outcomes]


def outcomes_of(results: list[dict]) -> list[dict]:
    """Every reading's outcome record from `publish_readings`' results."""
    return [outcome for result in results for outcome in result.get("outcomes") or []]


def coverage_summary(outcomes: list[dict]) -> dict[str, dict]:
    """Per extraction path: readings, evidence complete (reproducible), reopened, in a built request, and decisions
    (with the reasons of what was held, refused or left v1-only). A pure function of `outcomes_of` records."""
    summary: dict[str, dict] = {}
    for item in outcomes:
        row = summary.setdefault(item["path"], {"readings": 0, "evidence_complete": 0, "reopened": 0, "request_built": 0,
                                                "decisions": Counter(), "reasons": Counter()})
        row["readings"] += 1
        row["evidence_complete"] += item["evidence"] == "reproducible"
        row["reopened"] += bool(item["reopened"])
        row["request_built"] += bool(item["in_request"])
        row["decisions"][item["decision"]] += 1
        if item["decision"] not in ("published", "evidence_added"):
            row["reasons"][item["reason"]] += 1
    return {path: {**row, "decisions": dict(row["decisions"]), "reasons": dict(row["reasons"])}
            for path, row in sorted(summary.items())}


class L5Publish:
    """The pipeline's step (a mixin): after the v1 store, publishes `self.evidenced` (and the run's derived rows) when the
    flag is on. `_l5_start` reads the log's slots once, before reading, so readers know the company's ID. The run's
    outcomes stay in `self.l5_outcomes`."""

    _l5_book: SlotBook | None = None
    l5_outcomes: list = []

    def _l5_start(self, state: dict) -> None:
        if not publish_enabled():
            return
        try:
            self._l5_book = SlotBook.load(self.control, state.get("companyId") or state.get("company_id"))
        except ControlError as error:
            self.log(f"{self.symbol}: L5 slots not read, nothing will be published: {error}"[:300])
            return
        if self._l5_book.company_id:
            self._l5_company = (self._l5_book.company_id, str(state.get("cik") or ""))

    def _l5_currencies(self) -> dict:
        """The reporting currency v1 records for each filing that has one (business_kpi_filings.currency)."""
        return {accession: filing.get("currency") for accession, filing in (getattr(self, "filings", None) or {}).items()
                if isinstance(filing, dict) and "currency" in filing}

    def _publish_l5(self, derived: list = (), owner: bool = False, written: list[dict] = ()) -> list[dict]:
        """`written`: the run's v1 rows; those with no evidence at all are reported (v1_only), never left unsaid."""
        readings = list(getattr(self, "evidenced", None) or [])
        if not publish_enabled() or not (readings or derived or written):
            return []
        have = {_key(reading.row) for reading in readings} | {_key(_row_of(item)) for item in derived}
        readings += [EvidencedReading(row, (), path=path_of(row, owner)) for row in written
                     if row.get("validation_status") == "verified" and _key(row) not in have and row.get("method") != "derived"]
        results = publish_readings(self.control, readings, run_id=getattr(self.control, "run_id", None) or "",
                                   job=f"extract:{self.symbol}", stored=dict(self.values), derived=list(derived),
                                   company_id=self._l5_book.company_id if self._l5_book else None, book=self._l5_book,
                                   log=self.log, filing_currencies=self._l5_currencies(), owner=owner)
        self.l5_outcomes = outcomes_of(results)
        return results
