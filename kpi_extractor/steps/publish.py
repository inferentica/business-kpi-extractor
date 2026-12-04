"""The pipeline's way to L5 (contract v2), switched off unless `L5_PUBLISH_ENABLED` is "true" or "1" in the runner's
environment. It is never set in production; with it unset this step reads, builds and sends nothing, and the v1 `store`
path is the only writer, unchanged.

With it on, once per run the control plane's read-only `l5_slots` says what the log serves for the run's companies
(ops/slots.py). After a successful v1 store, the readings that carry v2 evidence (`EvidencedReading`: the stored row,
its typed evidence and the registrations of the documents it cites) become one publication request per filing, in
filing order, each sent as the control plane's `publish` operation:
- a slot that serves nothing gets a PUBLISH (a withdrawn one, `republish`), under the period's default basis and the
  series' definition (ops/slots.py names a new series);
- a slot already serving the same figure gets the evidence alone (another disclosure: an earlier one moves availability);
- a slot serving a different figure is logged and left for review: the extractor never corrects on its own;
- a derived row (Q4, H2, a year from quarters) becomes a derivation (domain/derivation.py) only when every input is a
  served or same-request observation with its serving event and availability, and the rule gives the stored figure
  exactly; otherwise it stays v1-only, logged.
A reading whose row was not stored as verified with the same value is left out. A request this side refuses or the
control plane refuses is reported, never retried with other content, and never fails the v1 run.
"""
from __future__ import annotations

import os
from collections import defaultdict
from dataclasses import dataclass

from ..domain.derivation import (DerivationRefused, DerivationValue, IncompleteLineage, derivation_evidence, exact,
                                 fy_from_quarters, h2_from_fy_less_h1, q4_from_fy_less_q1_q3)
from ..evidence import Evidence
from ..ops.control import ControlError
from ..ops.publication import Observation, PublicationBuildError, PublicationRequest, publish_payload
from ..ops.slots import SlotBook

FLAG = "L5_PUBLISH_ENABLED"
CALC_CONFIG = {"rules": "domain/derivation.py"}


def publish_enabled(env=None) -> bool:
    """The backend's rule (business-kpi-workflow `publishEnabled`): only "true" or "1" switch it on."""
    return (os.environ if env is None else env).get(FLAG) in ("true", "1")


@dataclass(frozen=True)
class EvidencedReading:
    """A stored figure with its v2 evidence: what a reader hands the pipeline beside the v1 row it stores. The slot's
    basis, definition and head come from `l5_slots` unless given."""
    row: dict                          # the v1 value row as `store` wrote it
    evidence: tuple[Evidence, ...]
    company_id: str | None = None
    definition_ref: str | None = None
    basis_ref: str | None = None
    documents: tuple[dict, ...] = ()   # registrations (evidence contract section 2) of the documents the evidence cites
    predecessor_event_id: str | None = None
    reason_code: str = "first_disclosure"


def _key(row: dict) -> tuple:
    return row["group_key"], row["kpi_key"], str(row["fiscal_year"]), row["fiscal_period"]


def _kept(row: dict, stored: dict | None) -> bool:
    if row.get("validation_status") != "verified":
        return False
    if stored is None:
        return True
    held = stored.get((row["group_key"], row["kpi_key"], row["fiscal_year"], row["fiscal_period"])) or stored.get(_key(row))
    return held is not None and held.get("validation_status") == "verified" and float(held["value"]) == float(row["value"])


# --- derived rows ------------------------------------------------------------------------------------------------------

def _rule(row: dict):
    """The rule a derived row was worked out by, its inputs' periods, and the places it was rounded to; None for one no
    served inputs can reproduce (FY less nine months: nine months are never a served observation)."""
    how = (row.get("locator") or {}).get("derived_as")
    period = row["fiscal_period"]
    if period == "H2" and how == "FY - H1":
        return h2_from_fy_less_h1, {"fy": "FY", "h1": "H1"}, 2
    if period == "Q4" and how == "year less its quarters":
        return q4_from_fy_less_q1_q3, {"fy": "FY", "q1": "Q1", "q2": "Q2", "q3": "Q3"}, None
    if period == "FY" and how == "sum of its quarters":
        return fy_from_quarters, {"q1": "Q1", "q2": "Q2", "q3": "Q3", "q4": "Q4"}, None
    return None


def _input(book: SlotBook, company: str, row: dict, period: str, placed: dict) -> DerivationValue | None:
    probe = {**row, "fiscal_period": period}
    basis = book.basis_of(company, probe)
    if (here := placed.get(_key(probe))) is not None:     # published by this very request
        ref, event, value, evidence = here
        return DerivationValue(exact(value["value"]), value["unit"], value.get("currency"), basis, str(value["fiscal_year"]),
                               period, ref, event, evidence.source_published_at, evidence.source_published_precision,
                               evidence.source_published_confidence, evidence.source_published_zone)
    head = book.head(company, probe, basis)
    if head is None or head.get("observation_id") is None or head.get("head_type") == "WITHDRAW":
        return None
    return DerivationValue(exact(head["value"]), head["unit"], head.get("currency"), basis, str(head["fiscal_year"]), period,
                           head["observation_id"], head["head_event_id"], head.get("available_at"),
                           head.get("available_precision") or "unknown", head.get("available_confidence") or "unknown",
                           head.get("available_zone"))


def derived_evidence(book: SlotBook, company: str, row: dict, placed: dict) -> tuple[Evidence | None, str]:
    """The derivation evidence of a stored derived row, or None and why it stays v1-only."""
    rule = _rule(row)
    if rule is None:
        return None, f"{(row.get('locator') or {}).get('derived_as') or 'its rule'} has no served inputs to name"
    build, names, places = rule
    inputs = {name: _input(book, company, row, period, placed) for name, period in names.items()}
    if missing := [names[name] for name, value in inputs.items() if value is None]:
        return None, f"inputs not served: {', '.join(missing)}"
    try:
        result = build(**inputs, rounding=places)
        if result.value != exact(row["value"]):
            return None, f"the rule gives {result.value}, the stored figure is {row['value']}"
        return derivation_evidence(result, reader_version=_version(), config=CALC_CONFIG), ""
    except (DerivationRefused, IncompleteLineage) as error:
        return None, str(error)


def _version() -> str:
    from ..sources.documents import reader_version
    return reader_version()


# --- requests ----------------------------------------------------------------------------------------------------------

def _filing_order(item: tuple[str, list]) -> tuple:
    rows = [entry.row if isinstance(entry, EvidencedReading) else entry for entry in item[1]]
    return min(str(row.get("filed_at") or "") for row in rows), item[0]


def publish_readings(control, readings: list[EvidencedReading], *, run_id: str, job: str, actor_ref: str = "extractor",
                     stored: dict | None = None, derived: list[dict] = (), company_id: str | None = None,
                     book: SlotBook | None = None, env=None, log=print) -> list[dict]:
    """Sends the requests when the flag is on; returns what happened to each filing ([] when off, with no call made)."""
    if not publish_enabled(env) or not (readings or derived):
        return []
    by_filing: dict[str, list] = defaultdict(list)
    for reading in readings:
        if _kept(reading.row, stored):
            by_filing[reading.row.get("source_accession") or ""].append(reading)
    for row in derived:
        if _kept(row, stored):
            by_filing[row.get("source_accession") or ""].append(row)
    if not by_filing:
        return []
    book = book or SlotBook.load(control, company_id)
    company = company_id or book.company_id or next((r.company_id for r in readings if r.company_id), None)
    if company is None:
        log("L5 publish: the company's ID is not known, nothing sent")
        return [{"filing": "", "status": "refused", "reason": "company_id unknown"}]
    return [_publish_filing(control, book, company, filing, items, run_id, job, actor_ref, log)
            for filing, items in sorted(by_filing.items(), key=_filing_order)]


def _publish_filing(control, book: SlotBook, company: str, filing: str, items: list, run_id: str, job: str,
                    actor_ref: str, log) -> dict:
    request = PublicationRequest(run_id=run_id, job=job, filing=filing, actor_ref=actor_ref)
    placed: dict[tuple, tuple] = {}
    available: dict[str, tuple] = {}
    skipped: list[str] = []
    try:
        for reading in (item for item in items if isinstance(item, EvidencedReading)):
            decision = book.decide(company, reading.row)
            if decision.action == "skip":
                skipped.append(f"{'.'.join(_key(reading.row))}: {decision.why}")
                continue
            for document in reading.documents:
                request.register(document)
            if decision.action == "add":
                for evidence in reading.evidence:
                    request.add_evidence(decision.observation_id, evidence)
                continue
            ref = request.observe(Observation.from_row(
                reading.row, company_id=company, definition_ref=reading.definition_ref or decision.definition_ref,
                basis_ref=reading.basis_ref or decision.basis_ref, evidence=reading.evidence))
            reason = decision.reason_code if decision.reason_code != "first_disclosure" else reading.reason_code
            event = request.publish(ref, predecessor_event_id=reading.predecessor_event_id or decision.predecessor_event_id,
                                    reason_code=reason, related_event_ids=decision.related_event_ids)
            first = next((e for e in reading.evidence if e.completeness == "reproducible"), reading.evidence[0])
            placed[_key(reading.row)] = (ref, event, reading.row, first)
            available[ref] = (first.source_published_at, first.source_published_precision,
                              first.source_published_confidence, first.source_published_zone)
        for row in (item for item in items if isinstance(item, dict)):
            evidence, why = derived_evidence(book, company, row, placed)
            decision = book.decide(company, row)
            if evidence is None or decision.action == "skip":
                skipped.append(f"{'.'.join(_key(row))} (derived): {why or decision.why}")
                continue
            if decision.action == "add":
                request.add_evidence(decision.observation_id, evidence)
                continue
            ref = request.observe(Observation.from_row(row, company_id=company, definition_ref=decision.definition_ref,
                                                       basis_ref=decision.basis_ref, evidence=(evidence,)))
            request.publish(ref, predecessor_event_id=decision.predecessor_event_id, reason_code=decision.reason_code,
                            related_event_ids=decision.related_event_ids)
            available[ref] = (evidence.source_published_at, evidence.source_published_precision,
                              evidence.source_published_confidence, evidence.source_published_zone)
        for note in skipped:
            log(f"L5 publish: {filing} {note}")
        built = request.build()
    except PublicationBuildError as error:
        if "publishes nothing" in str(error):
            return {"filing": filing, "status": "nothing", "skipped": skipped}
        log(f"L5 publish: {filing} not sent: {error}")
        return {"filing": filing, "status": "refused", "reason": str(error), "skipped": skipped}
    try:
        answer = control.call("publish", **publish_payload(built))
    except ControlError as error:
        log(f"L5 publish: {filing} failed: {error}")
        return {"filing": filing, "status": "failed", "operation_id": built["operation_id"], "reason": str(error)[:300],
                "skipped": skipped}
    book.record(built, answer, available)
    return {"filing": filing, "status": "sent", "operation_id": built["operation_id"], "answer": answer, "skipped": skipped,
            "request": built}


class L5Publish:
    """The pipeline's step (a mixin): after the v1 store, publishes `self.evidenced` (and the run's derived rows) when the
    flag is on. `_l5_start` reads the log's slots once, before reading, so readers know the company's ID."""

    _l5_book: SlotBook | None = None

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

    def _publish_l5(self, derived: list[dict] = ()) -> list[dict]:
        readings = getattr(self, "evidenced", None) or []
        if not publish_enabled() or not (readings or derived):
            return []
        return publish_readings(self.control, readings, run_id=getattr(self.control, "run_id", None) or "",
                                job=f"extract:{self.symbol}", stored=dict(self.values), derived=list(derived),
                                company_id=self._l5_book.company_id if self._l5_book else None, book=self._l5_book,
                                log=self.log)
