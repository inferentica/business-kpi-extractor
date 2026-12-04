"""Builds the backend's publication request (contract v1) from one stored value: not wired into the pipeline.

The backend owns the contract (quotiva-co/quotiva, docs/architecture/quotiva-v2-contracts.md sections 2 and 4) and judges
every request in its database; this module only shapes what the extractor already read. Rules it keeps:
- Evidence is native only when the value's locator names every field its kind needs. A legacy free-form locator that
  lacks one is refused with `PublicationBuildError` (naming what is missing); nothing is filled in or guessed.
- `operation_id` is derived from (run id, job, filing accession, slot), so a retry of the same operation reuses it.
- Derived and chart-read values have no native evidence here and are refused.
The request is sent as the control plane's `publish` operation: control.call("publish", **publish_payload(request)).
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

CONTRACT_VERSION = 1
# The presentation columns of the stored value that travel as the observation's attributes.
_ATTRIBUTES = ("group_label", "group_kind", "group_order", "kpi_label", "kpi_order")


class PublicationBuildError(ValueError):
    """The value cannot be published natively; `missing` names the evidence fields it lacks."""

    def __init__(self, message: str, missing: tuple[str, ...] = ()):
        super().__init__(message)
        self.missing = missing


@dataclass(frozen=True)
class EvidenceSource:
    """Where the filing is and when it was published, as the extractor knows them."""
    accession: str
    document: str | None = None
    published_at: str | None = None
    published_precision: str = "unknown"  # "second" | "date" | "unknown"
    published_confidence: str = "unknown"  # "source" | "stored" | "unknown"
    reader: str | None = None
    reader_version: str | None = None
    archive_key: str | None = None
    document_sha256: str | None = None


def slot_of(company_id: str, value: dict, basis_ref: str) -> str:
    return "/".join((company_id, value["group_key"], value["kpi_key"], str(value["fiscal_year"]), value["fiscal_period"], basis_ref))


def operation_id(run_id: str, job: str, accession: str, slot: str) -> str:
    """The same (run, job, filing, slot) always gives the same ID; any difference gives another."""
    digest = hashlib.sha256("\x1f".join((run_id, job, accession, slot)).encode()).hexdigest()
    return f"ext_{digest[:40]}"


def _missing(locator: dict, fields: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(name for name in fields if locator.get(name) in (None, ""))


def _xbrl_locator(value: dict) -> dict:
    locator = value["locator"]
    dimensions = locator.get("members") if isinstance(locator.get("members"), dict) else locator.get("dimensions")
    if not isinstance(dimensions, dict):
        raise PublicationBuildError("xbrl locator names no dimensions (an empty dict means none)", ("dimensions",))
    instant = locator.get("instant") is True or locator.get("duration") == "instant"
    if instant:
        period = {"instant": value["period_end"]}
    elif locator.get("start"):
        period = {"start": locator["start"], "end": value["period_end"]}
    else:
        raise PublicationBuildError("xbrl locator gives a duration fact no start date", ("period.start",))
    return {"concept": locator["concept"], "dimensions": dimensions, "period": period,
            **({"decimals": locator["precision"]} if locator.get("precision") is not None else {})}


def _table_locator(locator: dict, printed_text: str | None) -> dict:
    missing = _missing(locator, ("table", "row_label", "header"))
    if missing:
        raise PublicationBuildError(f"table locator lacks {', '.join(missing)}", tuple("column_header" if m == "header" else m for m in missing))
    return {"table": str(locator["table"]), **({"table_context": locator["context"]} if locator.get("context") else {}),
            "row_label": locator["row_label"], "row_index": int(locator["row"]),
            "column_header": locator["header"], "column_index": int(locator["col"])}


def _text_locator(locator: dict) -> dict:
    return {"block_id": str(locator["block"]), "quote": locator["quote"], "value_text": locator["value_text"]}


def _kind(value: dict) -> str:
    locator = value.get("locator") or {}
    if value.get("method") == "derived" or "derived_from" in locator:
        raise PublicationBuildError("derived values need served input observations; no native evidence is built from them")
    if value.get("method") == "chart":
        raise PublicationBuildError("chart readings are page evidence, which this builder does not build")
    if isinstance(locator.get("concept"), str) and ("members" in locator or "dimensions" in locator):
        return "xbrl"
    if locator.get("table") is not None and isinstance(locator.get("row"), int) and isinstance(locator.get("col"), int):
        return "table"
    if locator.get("block") is not None and locator.get("quote") and locator.get("value_text"):
        return "text"
    raise PublicationBuildError("the locator names no xbrl fact, table cell or quoted sentence (legacy locator)")


def evidence_from_value(value: dict, source: EvidenceSource, printed_text: str | None = None, unit_text: str | None = None) -> dict:
    """One evidence record for the value, or `PublicationBuildError`. `printed_text` is the value as printed (a cell's
    text): required for a table cell, optional for the others where the locator already carries it."""
    kind = _kind(value)
    locator = value["locator"]
    if kind == "xbrl":
        located, printed = _xbrl_locator(value), printed_text
    elif kind == "table":
        located, printed = _table_locator(locator, printed_text), printed_text
        if not printed:
            raise PublicationBuildError("a table cell needs its printed text", ("printed_text",))
    else:
        located, printed = _text_locator(locator), printed_text or locator["value_text"]
    published, precision, confidence = source.published_at, source.published_precision, source.published_confidence
    if published is None and value.get("filed_at"):
        published, precision, confidence = value["filed_at"], "date", "stored"  # the stored filing date, no more precise
    default_reader = "ai-locator+code" if value.get("method") == "ai" and kind != "xbrl" else {"xbrl": "xbrl", "table": "table", "text": "anchor-phrase"}[kind]
    scale_text = locator.get("scale_text")
    evidence = {
        "kind": kind, "accession": source.accession, "document": source.document or source.accession,
        "document_sha256": source.document_sha256, "archive_key": source.archive_key, "printed_text": printed,
        "unit_text": unit_text, "scale_text": scale_text,
        "source_published_at": published, "source_published_precision": precision, "source_published_confidence": confidence,
        "reader": source.reader or default_reader, "reader_version": source.reader_version,
        "completeness": "reproducible", "locator": located,
    }
    return {key: item for key, item in evidence.items() if item is not None}


def _observation(value: dict, company_id: str, definition_ref: str, basis_ref: str, evidence: dict) -> dict:
    if value.get("validation_status") != "verified":
        raise PublicationBuildError(f"a {value.get('validation_status')} value is not published")
    attributes = {name: value[name] for name in _ATTRIBUTES if value.get(name) is not None}
    return {
        "ref": "o1", "company_id": company_id, "group_key": value["group_key"], "kpi_key": value["kpi_key"],
        "fiscal_year": str(value["fiscal_year"]), "fiscal_period": value["fiscal_period"], "period_end": value["period_end"],
        "value": value["value"], "unit": value["unit"], "currency": value.get("currency"), "definition_ref": definition_ref,
        "basis_ref": basis_ref, **({"attributes": attributes} if attributes else {}), "validity": "valid", "evidence": [evidence],
    }


def build_publish_request(
    value: dict, *, company_id: str, source: EvidenceSource, run_id: str, job: str, definition_ref: str, basis_ref: str,
    printed_text: str | None = None, unit_text: str | None = None, predecessor_event_id: str | None = None,
    event_type: str = "PUBLISH", reason_code: str = "first_disclosure", replaces_observation_id: str | None = None,
    public_keys: list[dict] | None = None, actor_ref: str = "extractor",
) -> dict:
    """The contract-v1 request that publishes (or corrects / restates) one stored value. `predecessor_event_id` is the
    slot's head this decision was made against (None for a slot that never had an event)."""
    evidence = evidence_from_value(value, source, printed_text, unit_text)
    event = {"type": event_type, "observation": "o1", "predecessor_event_id": predecessor_event_id, "reason_code": reason_code,
             **({"replaces_observation_id": replaces_observation_id} if replaces_observation_id else {})}
    return {
        "contract_version": CONTRACT_VERSION,
        "operation_id": operation_id(run_id, job, source.accession, slot_of(company_id, value, basis_ref)),
        "actor": {"kind": "extractor", "ref": actor_ref},
        "observations": [_observation(value, company_id, definition_ref, basis_ref, evidence)],
        **({"public_keys": public_keys} if public_keys else {}),
        "events": [event],
    }


def build_withdrawal_request(
    *, observation_id: str, predecessor_event_id: str, company_id: str, value: dict, run_id: str, job: str, accession: str,
    basis_ref: str, reason_code: str = "not_in_source", reason_text: str | None = None, actor_ref: str = "extractor",
) -> dict:
    """The request that withdraws the observation a slot serves; `value` only names the slot."""
    return {
        "contract_version": CONTRACT_VERSION,
        "operation_id": operation_id(run_id, job, accession, slot_of(company_id, value, basis_ref) + "/withdraw"),
        "actor": {"kind": "extractor", "ref": actor_ref},
        "events": [{"type": "WITHDRAW", "observation": observation_id, "predecessor_event_id": predecessor_event_id,
                    "reason_code": reason_code, **({"reason_text": reason_text} if reason_text else {})}],
    }


def publish_payload(request: dict) -> dict:
    """The keyword payload of `ControlPlane.call("publish", **payload)`, which adds the operation and the run's ID."""
    return {"contract_version": CONTRACT_VERSION, "request": request}
