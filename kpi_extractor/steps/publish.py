"""The pipeline's way to L5 (contract v2), switched off unless `L5_PUBLISH_ENABLED` is "true" or "1" in the runner's
environment. It is never set in production; with it unset this step builds and sends nothing, and the v1 `store` path
is the only writer, unchanged.

After a successful v1 store, the readings that carry v2 evidence (`EvidencedReading`: the stored row, its typed evidence
and the registrations of the documents it cites) become one publication request per filing, sent as the control
plane's `publish` operation. A reading whose row was not stored as verified with the same value is left out: L5 never
gets a figure v1 did not keep. A request this side refuses (no reproducible evidence, an unregistered document) or the
control plane refuses is reported, never retried with other content, and never fails the v1 run.
"""
from __future__ import annotations

import os
from collections import defaultdict
from dataclasses import dataclass

from ..evidence import Evidence
from ..ops.control import ControlError
from ..ops.publication import Observation, PublicationBuildError, PublicationRequest, publish_payload

FLAG = "L5_PUBLISH_ENABLED"


def publish_enabled(env=None) -> bool:
    """The backend's rule (business-kpi-workflow `publishEnabled`): only "true" or "1" switch it on."""
    return (os.environ if env is None else env).get(FLAG) in ("true", "1")


@dataclass(frozen=True)
class EvidencedReading:
    """A stored figure with its v2 evidence: what a reader hands the pipeline beside the v1 row it stores."""
    row: dict                          # the v1 value row as `store` wrote it
    evidence: tuple[Evidence, ...]
    company_id: str
    definition_ref: str
    basis_ref: str
    documents: tuple[dict, ...] = ()   # registrations (evidence contract section 2) of the documents the evidence cites
    predecessor_event_id: str | None = None  # the slot's head when this was decided; None for a slot never published
    reason_code: str = "first_disclosure"


def _kept(reading: EvidencedReading, stored: dict | None) -> bool:
    row = reading.row
    if row.get("validation_status") != "verified":
        return False
    if stored is None:
        return True
    held = stored.get((row["group_key"], row["kpi_key"], str(row["fiscal_year"]), row["fiscal_period"]))
    return held is not None and held.get("validation_status") == "verified" and float(held["value"]) == float(row["value"])


def requests_for(readings: list[EvidencedReading], *, run_id: str, job: str, actor_ref: str = "extractor",
                 stored: dict | None = None) -> list[tuple[str, dict | None, str | None]]:
    """(filing, request or None, why not) for each filing the kept readings come from."""
    by_filing: dict[str, list[EvidencedReading]] = defaultdict(list)
    for reading in readings:
        if _kept(reading, stored):
            by_filing[reading.row.get("source_accession") or ""].append(reading)
    out = []
    for filing, items in sorted(by_filing.items()):
        request = PublicationRequest(run_id=run_id, job=job, filing=filing, actor_ref=actor_ref)
        try:
            for reading in items:
                for document in reading.documents:
                    request.register(document)
                ref = request.observe(Observation.from_row(reading.row, company_id=reading.company_id,
                                                           definition_ref=reading.definition_ref,
                                                           basis_ref=reading.basis_ref, evidence=reading.evidence))
                request.publish(ref, predecessor_event_id=reading.predecessor_event_id, reason_code=reading.reason_code)
            out.append((filing, request.build(), None))
        except PublicationBuildError as error:
            out.append((filing, None, str(error)))
    return out


def publish_readings(control, readings: list[EvidencedReading], *, run_id: str, job: str, actor_ref: str = "extractor",
                     stored: dict | None = None, env=None, log=print) -> list[dict]:
    """Sends the requests when the flag is on; returns what happened to each filing ([] when off)."""
    if not publish_enabled(env) or not readings:
        return []
    outcomes = []
    for filing, request, why in requests_for(readings, run_id=run_id, job=job, actor_ref=actor_ref, stored=stored):
        if request is None:
            log(f"L5 publish: {filing} not sent: {why}")
            outcomes.append({"filing": filing, "status": "refused", "reason": why})
            continue
        try:
            answer = control.call("publish", **publish_payload(request))
            outcomes.append({"filing": filing, "status": "sent", "operation_id": request["operation_id"], "answer": answer})
        except ControlError as error:
            log(f"L5 publish: {filing} failed: {error}")
            outcomes.append({"filing": filing, "status": "failed", "operation_id": request["operation_id"],
                             "reason": str(error)[:300]})
    return outcomes


class L5Publish:
    """The pipeline's step (a mixin): after the v1 store, publishes `self.evidenced` when the flag is on."""

    def _publish_l5(self) -> list[dict]:
        readings = getattr(self, "evidenced", None) or []
        if not publish_enabled() or not readings:
            return []
        return publish_readings(self.control, readings, run_id=getattr(self.control, "run_id", None) or "",
                                job=f"extract:{self.symbol}", stored=dict(self.values), log=self.log)
