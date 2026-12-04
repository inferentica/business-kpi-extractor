"""Coverage measurement (Phase 2 finalization): how many of a company's readings reach a native publication request,
per extraction path, with no network and no control plane. Pure helpers over the real publish step:

- `RecordingPlane`: a stand-in control plane answering `l5_slots` (the slots given) and `publish` (committing every event
  with SYNTHETIC IDs, as publication.publish answers), recording every call.
- `measure(readings, derived, ...)`: the real `publish_readings` over readings and derived rows (flag forced on for the
  call only), returning `{"outcomes", "summary", "requests"}`; `summary` is `steps.publish.coverage_summary`.
- `owner_coverage(...)`: the real owner refresh (owner/refresh.py `OwnerRefresh.plan`) over given filings, readers and
  captured bytes, then `measure` of its evidenced rows and derived rows, exactly as the pipeline's `_run_owner` builds them.
- `pipeline_coverage(pipeline)`: the summary of a pipeline run's own outcomes (`L5Publish.l5_outcomes`).
Nothing here writes anywhere; the v1 rows are only read.
"""
from __future__ import annotations

from .publish import EvidencedReading, FLAG, coverage_summary, outcomes_of, path_of, publish_readings
from .publish_derived import owner_derived


class RecordingPlane:
    """The control plane as the publish step sees it, offline."""

    def __init__(self, slots: list[dict] = (), basis_defaults: list[dict] = (), company_id: str | None = None,
                 run_id: str = "run-coverage", owner_mappings: list[dict] = ()):
        self.run_id, self.calls, self._events = run_id, [], 0
        self.answer = {"slots": list(slots), "basis_defaults": list(basis_defaults), "owner_mappings": list(owner_mappings),
                       **({"company_id": company_id} if company_id else {})}

    def call(self, operation: str, **payload):
        self.calls.append((operation, payload))
        if operation == "l5_slots":
            return self.answer
        if operation != "publish":
            return {}
        request = payload["request"]
        refs = {o["ref"]: f"obs_synthetic_{n}" for n, o in enumerate(request.get("observations", []), self._events + 1)}
        events = []
        for event in request.get("events", []):
            self._events += 1
            events.append({"event_id": f"00000000-0000-4000-8000-{self._events:012d}", "index": len(events) + 1,
                           "type": event["type"], "observation_id": refs.get(event["observation"], event["observation"])})
        return {"result": {"outcome": "committed", "events": events, "observations": refs}}

    def requests(self) -> list[dict]:
        return [payload["request"] for operation, payload in self.calls if operation == "publish"]


def measure(readings: list[EvidencedReading], derived: list = (), *, company_id: str, slots: list[dict] = (),
            basis_defaults: list[dict] = (), stored: dict | None = None, filing_currencies: dict | None = None,
            owner: bool = False, log=lambda *_: None, owner_mappings: list[dict] = ()) -> dict:
    plane = RecordingPlane(slots, basis_defaults, company_id, owner_mappings=owner_mappings)
    results = publish_readings(plane, list(readings), run_id=plane.run_id, job="coverage", stored=stored,
                               derived=list(derived), company_id=company_id, env={FLAG: "true"}, log=log,
                               filing_currencies=filing_currencies, owner=owner)
    outcomes = outcomes_of(results)
    return {"outcomes": outcomes, "summary": coverage_summary(outcomes), "requests": plane.requests()}


def owner_coverage(symbol: str, spec: dict, values: list[dict], filings: dict, reports: list, releases: list, *,
                   facts, document, capture, company_id: str, slots: list[dict] = (), rejected=frozenset(),
                   filing_currencies: dict | None = None, owner_mappings: list[dict] = ()) -> dict:
    """The owner refresh's plan for the filings, then `measure` of what it wrote (plus `rows`: the v1 rows planned)."""
    from ..owner.refresh import OwnerRefresh

    refresh = OwnerRefresh(symbol, spec, values, filings, facts=facts, document=document, capture=capture,
                           rejected=rejected, mappings={m["line"]: m["mapping_ref"] for m in owner_mappings
                                                        if m.get("company_id") == company_id})
    plan = refresh.plan(reports, releases)
    readings = [EvidencedReading(row, (evidence,), documents=(source.payload(),) if source else (), path=path_of(row, True))
                for row, evidence, source in refresh.evidenced(plan)]
    evidenced = {id(reading.row) for reading in readings}
    unevidenced = [row for row in plan.rows if id(row) not in evidenced and row["method"] != "derived"]
    derived = owner_derived([row for row in plan.rows if row["method"] == "derived"], refresh.derived_inputs(plan))
    result = measure(readings + [EvidencedReading(row, (), path=path_of(row, True)) for row in unevidenced], derived,
                     company_id=company_id, slots=slots, filing_currencies=filing_currencies, owner=True,
                     owner_mappings=owner_mappings)
    return {**result, "rows": plan.rows}


def pipeline_coverage(pipeline) -> dict:
    """The per-path summary of a pipeline run with publication on (its `l5_outcomes`)."""
    outcomes = list(getattr(pipeline, "l5_outcomes", []) or [])
    return {"outcomes": outcomes, "summary": coverage_summary(outcomes)}
