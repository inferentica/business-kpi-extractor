"""Builds the backend's publication requests: contract version 2 from typed evidence (`PublicationRequest`), and the
deprecated contract-v1 builder (`build_publish_request`, `build_withdrawal_request`) kept for its fixtures.

The backend owns the contract (quotiva-co/quotiva, docs/architecture/quotiva-v2-contracts.md sections 2 and 4, and
docs/architecture/quotiva-v2-evidence.md) and judges every request in its database; this module only shapes what the
extractor already read, and refuses before sending what the backend would refuse:
- every evidence record passes `kpi_extractor.evidence.evidence_problem`; a reproducible one cites a document registered
  in the request (`source_documents`) or named as registered earlier, with the same company, bytes and disclosure;
- a PUBLISH, CORRECT or RESTATE of a new observation needs reproducible evidence (E-1): a reading the reader reopened,
  or a derivation whose every input names its observation and serving event;
- the actor is always the extractor: no caller sets owner, system or migration (the backend derives it from the run);
- `operation_id` is derived from (run id, job, filing, the slots and events), so a retry of the same operation reuses it.
Version-1 requests carrying evidence are refused by the backend since contract version 2 (evidence contract section 1);
the v1 builder stays only for a WITHDRAW and its fixtures. Nothing here is wired into production: the pipeline sends a
request only with `L5_PUBLISH_ENABLED` set (steps/publish.py), which is never on in production.
The request is sent as the control plane's `publish` operation: control.call("publish", **publish_payload(request)).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from ..domain.derivation import exact, exact_text
from ..domain.periods import CalendarRegime, FinancialPeriod, LegacyPeriodAttachment, is_standard_fiscal_label
from ..domain.registered_documents import evidence_document_problem, registration_problem
from ..domain.units import UnitDescriptor, unit_descriptor_problem
from ..evidence import Evidence, evidence_problem, sha256_hex
from ..evidence.printed import DEFER, printed_value_problem, reporting_currency
from ..registry.requests import validate_s2_section_item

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


def build_publish_request(  # deprecated: contract v1, refused by the backend for evidence since v2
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
    """The keyword payload of `ControlPlane.call("publish", **payload)`, which adds the operation and the run's ID. The
    envelope's version is the request's own (X-1). A request claiming any actor but the extractor is refused here."""
    actor = (request.get("actor") or {}).get("kind")
    if actor not in (None, "extractor"):
        raise PublicationBuildError(f"the extractor publishes as the extractor, never as {actor}")
    return {"contract_version": request.get("contract_version", CONTRACT_VERSION), "request": request}


# --- contract version 2 / 3 (FDT-S1 additive) ------------------------------------------------------------------------

CONTRACT_VERSION_V2 = 2
CONTRACT_VERSION_V3 = 3
# Reasons the extractor may give, per event type (contracts 2.4). Migration reasons (legacy_baseline, legacy_resync) and
# owner reasons (owner_removed) are never the extractor's.
REASONS = {
    "PUBLISH": ("first_disclosure", "backfill", "recast", "republish", "identity_decision", "calculation_input"),
    "CORRECT": ("misread_value", "wrong_period", "wrong_unit_scale", "wrong_location", "wrong_source", "input_corrected"),
    "RESTATE": ("issuer_restatement",),
}
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_EVENT_REF = re.compile(r"^#([0-9]+)$")


@dataclass(frozen=True)
class Observation:
    """One observation a request records: its slot, its exact value and its evidence (typed, contract v2)."""
    company_id: str
    group_key: str
    kpi_key: str
    fiscal_year: str
    fiscal_period: str
    period_end: str
    value: object                     # exact: Decimal, int, or a float stored by v1 (taken by its shortest repr)
    unit: str
    currency: str | None
    definition_ref: str
    basis_ref: str
    evidence: tuple[Evidence, ...]
    attributes: dict | None = None
    role: str | None = None           # "supporting": a calculation input, never served (contract v2 section 8.1); None: served
    financial_period_id: str | None = None
    unit_descriptor: UnitDescriptor | dict | None = None
    period_classification: str | None = None

    @classmethod
    def from_row(cls, row: dict, *, company_id: str, definition_ref: str, basis_ref: str,
                 evidence: tuple[Evidence, ...] | list[Evidence], role: str | None = None,
                 financial_period_id: str | None = None, unit_descriptor: UnitDescriptor | dict | None = None,
                 period_classification: str | None = None) -> "Observation":
        """An observation from a v1 value row as `store` wrote it (or a supporting input's row); only a verified figure is
        published."""
        if row.get("validation_status") != "verified":
            raise PublicationBuildError(f"a {row.get('validation_status')} value is not published")
        attributes = {name: row[name] for name in _ATTRIBUTES if row.get(name) is not None}
        return cls(company_id, row["group_key"], row["kpi_key"], str(row["fiscal_year"]), row["fiscal_period"],
                   str(row["period_end"])[:10], row["value"], row["unit"], row.get("currency"), definition_ref, basis_ref,
                   tuple(evidence), attributes or None, role,
                   financial_period_id or row.get("financial_period_id"),
                   unit_descriptor if unit_descriptor is not None else row.get("unit_descriptor"),
                   period_classification or row.get("period_classification"))

    @property
    def slot(self) -> str:
        period_part = (self.financial_period_id,) if self.financial_period_id else (self.fiscal_year, self.fiscal_period)
        parts = (self.company_id, self.group_key, self.kpi_key, *period_part, self.basis_ref)
        return "/".join(parts + (("supporting",) if self.role == "supporting" else ()))


class PublicationRequest:
    """A contract-v2 request: one operation, one batch. Observations get refs `o1`, `o2`, ...; events are numbered in
    request order from 1 (`#1` is the first event: contracts I-8), so a derivation input or a later event can name an
    event of the same request. `build()` checks everything this side can and returns the request."""

    def __init__(self, *, run_id: str, job: str, filing: str, actor_ref: str = "extractor",
                 filing_currencies: dict | None = None):
        self._operation = (run_id, job, filing)
        # Reporting currency per accession, as business_kpi_filings records it (contract v2 section 8.3: a bare "$" or
        # "¥" is that currency's sign); an accession not listed is left to the backend, which reads it itself.
        self._filing_currencies = dict(filing_currencies or {})
        self._actor_ref = actor_ref
        self._documents: dict[str, dict] = {}       # registered in this request
        self._known: dict[str, dict] = {}           # registered in the log earlier (not sent again)
        self._observations: list[tuple[str, Observation]] = []
        self._evidence: list[tuple[str, Evidence]] = []
        self._validity: list[dict] = []
        self._events: list[dict] = []
        self._public_keys: list[dict] = []
        self._calendar_regimes: list[dict] = []
        self._financial_periods: list[dict] = []
        self._legacy_period_attachments: list[dict] = []
        self._taxonomy_versions: list[dict] = []
        self._taxonomy_version_states: list[dict] = []
        self._classification_assertions: list[dict] = []
        self._entity_annotations: list[dict] = []
        self._candidates: list[dict] = []
        self._candidate_states: list[dict] = []
        self._decision_evidence: list[dict] = []

    # --- sections ---------------------------------------------------------------------------------------------------

    def add_calendar_regime(self, regime: CalendarRegime | dict) -> str:
        """Register an FDT-S1 issuer calendar regime (upgrades request to contract_version 3)."""
        item = regime if isinstance(regime, CalendarRegime) else CalendarRegime.from_dict(regime)
        payload = item.to_payload()
        self._calendar_regimes.append(payload)
        return payload["calendar_regime_id"]

    def add_financial_period(self, period: FinancialPeriod | dict) -> str:
        """Register an FDT-S1 issuer financial period (upgrades request to contract_version 3)."""
        item = period if isinstance(period, FinancialPeriod) else FinancialPeriod.from_dict(period)
        payload = item.to_payload()
        self._financial_periods.append(payload)
        return payload["financial_period_id"]

    def add_legacy_period_attachment(self, attachment: LegacyPeriodAttachment | dict) -> None:
        """Register an FDT-S1 legacy period attachment (upgrades request to contract_version 3)."""
        item = attachment if isinstance(attachment, LegacyPeriodAttachment) else LegacyPeriodAttachment.from_dict(attachment)
        payload = item.to_payload()
        att_id = payload.get("attachment_id")
        if not isinstance(att_id, str) or not _UUID.match(att_id):
            raise PublicationBuildError("legacy_period_attachment requires a valid UUID attachment_id")
        self._legacy_period_attachments.append(payload)

    def add_taxonomy_version(self, item: dict) -> str:
        payload = validate_s2_section_item("taxonomy_version", item)
        self._taxonomy_versions.append(payload)
        return payload["taxonomy_version"]

    def add_taxonomy_version_state(self, item: dict) -> str:
        payload = validate_s2_section_item("taxonomy_version_state", item)
        self._taxonomy_version_states.append(payload)
        return payload["record_id"]

    def add_classification_assertion(self, item: dict) -> str:
        payload = validate_s2_section_item("classification_assertion", item)
        self._classification_assertions.append(payload)
        return payload["assertion_id"]

    def add_entity_annotation(self, item: dict) -> str:
        payload = validate_s2_section_item("entity_annotation", item)
        self._entity_annotations.append(payload)
        return payload["annotation_id"]

    def add_candidate(self, item: dict) -> None:
        self._candidates.append(dict(item))

    def add_candidate_state(self, item: dict) -> None:
        self._candidate_states.append(dict(item))

    def add_decision_evidence(self, item: dict) -> None:
        self._decision_evidence.append(dict(item))

    def register(self, document: dict, *, already_registered: bool = False) -> str:
        """A source document the evidence cites; `already_registered` for one the log holds (checked, not sent)."""
        if problem := registration_problem(document):
            raise PublicationBuildError(problem)
        ref = document["document_ref"]
        held = self._documents.get(ref) or self._known.get(ref)
        if held is not None and held != document:
            raise PublicationBuildError(f"document {ref} is registered twice with different fields")
        (self._known if already_registered else self._documents)[ref] = dict(document)
        return ref

    def observe(self, observation: Observation) -> str:
        if not observation.evidence:
            raise PublicationBuildError("an observation carries at least one evidence record")
        if observation.role not in (None, "supporting"):
            raise PublicationBuildError(f"an observation's role is served (none) or supporting, not {observation.role}")
        if observation.fiscal_period == "9M" and observation.role != "supporting" and (
            observation.financial_period_id is None or observation.period_classification == "standard_nine_months"
        ):
            raise PublicationBuildError("fiscal period 9M is a supporting observation's only (contract v2 section 8.1)")
        if not is_standard_fiscal_label(observation.fiscal_year, observation.fiscal_period) and not observation.financial_period_id:
            raise PublicationBuildError("nonstandard fiscal period requires financial_period_id (contract_version 3)")
        if observation.unit_descriptor is not None:
            if problem := unit_descriptor_problem(observation.unit_descriptor, observation.unit, observation.currency):
                raise PublicationBuildError(f"invalid unit_descriptor: {problem}")
        ref = f"o{len(self._observations) + 1}"
        self._observations.append((ref, observation))
        return ref

    def add_evidence(self, observation_id: str, evidence: Evidence, continuity: dict | None = None) -> None:
        """Another disclosure of an observation already recorded (contracts 2.4 scenario 7): no event; an earlier verified
        disclosure moves its availability, a later one adds the record only. `continuity` (contract v2 section 8.2,
        `{"basis", "ref"}`) says why this printing is that observation; equal numbers never do."""
        # The bases and their references (one contract with the backend, 20261206100400): xbrl_fact and the owner mapping
        # name no reference; a registry mapping names its `map_…` ID; a relationship (owner Decision 1, 2026-12-05:
        # controlled relationship continuity) names the exact live SAME/RENAMED decision. The backend checks the record
        # against the exact reference; naming one proves nothing by itself.
        basis, ref = (continuity or {}).get("basis"), (continuity or {}).get("ref")
        if not (basis == "xbrl_fact" and not ref or basis == "mapping" and (not ref or str(ref).startswith("map_"))
                or basis == "relationship" and _UUID.match(str(ref or ""))):
            raise PublicationBuildError("evidence added to a recorded observation needs its continuity basis (contract v2 "
                                        "section 8.2): xbrl_fact, mapping (owner, or a registry map_ reference) or "
                                        "relationship (the exact decision)")
        self._evidence.append((observation_id, evidence, dict(continuity)))

    def add_public_keys(self, keys: list[dict]) -> None:
        self._public_keys.extend(keys)

    def publish(self, observation: str, *, predecessor_event_id: str | None = None, reason_code: str = "first_disclosure",
                related_event_ids: tuple[str, ...] = (), continuity: dict | None = None) -> str:
        """`continuity` (Phase 3): the exact registry decision a new period of an existing series continues on —
        `{"kind": "mapping", "ref": "map_…"}` or `{"kind": "relationship", "ref": <uuid>}`; the backend checks it."""
        if continuity is not None and not (continuity.get("kind") == "mapping" and str(continuity.get("ref", "")).startswith("map_")
                                           or continuity.get("kind") == "relationship" and _UUID.match(str(continuity.get("ref", "")))):
            raise PublicationBuildError(f"PUBLISH continuity must name a registry mapping or relationship: {continuity}")
        return self._event("PUBLISH", observation, predecessor_event_id, reason_code, related_event_ids=related_event_ids,
                           continuity=continuity)

    def correct(self, observation: str, *, replaces_observation_id: str, predecessor_event_id: str, reason_code: str,
                proof: tuple[str, ...], related_event_ids: tuple[str, ...] = (), reason_text: str | None = None) -> str:
        """Quotiva read it wrong: the new observation replaces the slot's, which becomes invalid on `proof` (evidence IDs
        or `o1#0` refs of this request, V-2). `input_corrected` (a derived figure following its input's correction)
        names the input's event in `related_event_ids`."""
        if not proof:
            raise PublicationBuildError("a CORRECT needs the proof that the old reading was wrong (V-2)")
        if reason_code == "input_corrected" and not related_event_ids:
            raise PublicationBuildError("an input_corrected CORRECT names the event that corrected its input")
        self._validity.append({"observation": replaces_observation_id, "state": "invalid", "reason_code": reason_code,
                               "evidence_ids": list(proof)})
        return self._event("CORRECT", observation, predecessor_event_id, reason_code, replaces_observation_id,
                           related_event_ids, reason_text=reason_text)

    def restate(self, observation: str, *, replaces_observation_id: str, predecessor_event_id: str, continuity: dict,
                reason_code: str = "issuer_restatement") -> str:
        """The issuer revised the figure on an unchanged basis; `continuity` is its evidence (contracts 2.3)."""
        if not continuity or continuity.get("kind") not in ("issuer_statement", "relationship"):
            raise PublicationBuildError("a RESTATE needs continuity evidence: an issuer statement or a SAME relationship")
        return self._event("RESTATE", observation, predecessor_event_id, reason_code, replaces_observation_id,
                           continuity=continuity)

    def _event(self, kind: str, observation: str, predecessor: str | None, reason: str, replaces: str | None = None,
               related_event_ids: tuple[str, ...] = (), continuity: dict | None = None, reason_text: str | None = None) -> str:
        if reason not in REASONS[kind]:
            raise PublicationBuildError(f"reason {reason} is not the extractor's for a {kind}")
        if predecessor is not None and (match := _EVENT_REF.match(predecessor)) and not 1 <= int(match[1]) <= len(self._events):
            raise PublicationBuildError(f"predecessor {predecessor} names no earlier event of this request")
        event = {"type": kind, "observation": observation, "predecessor_event_id": predecessor, "reason_code": reason,
                 **({"replaces_observation_id": replaces} if replaces else {}),
                 **({"related_event_ids": list(related_event_ids)} if related_event_ids else {}),
                 **({"continuity": continuity} if continuity else {}),
                 **({"reason_text": reason_text} if reason_text else {})}
        self._events.append(event)
        return f"#{len(self._events)}"

    # --- the request ------------------------------------------------------------------------------------------------

    def build(self, *, allow_registry_only: bool = False) -> dict:
        refs = {ref: observation for ref, observation in self._observations}
        observations = []
        for ref, observation in self._observations:
            evidence = [self._checked(item, observation.company_id, ref) for item in observation.evidence]
            if problem := self._printing_problem(evidence, observation):
                raise PublicationBuildError(f"evidence for {ref}: {problem}")
            unit_desc = (observation.unit_descriptor.to_dict()
                         if isinstance(observation.unit_descriptor, UnitDescriptor)
                         else dict(observation.unit_descriptor) if observation.unit_descriptor is not None else None)
            observations.append({
                "ref": ref, "company_id": observation.company_id, "group_key": observation.group_key,
                "kpi_key": observation.kpi_key, "fiscal_year": observation.fiscal_year,
                "fiscal_period": observation.fiscal_period, "period_end": observation.period_end,
                "value": exact_text(exact(observation.value)), "unit": observation.unit, "currency": observation.currency,
                "definition_ref": observation.definition_ref, "basis_ref": observation.basis_ref,
                **({"financial_period_id": observation.financial_period_id} if observation.financial_period_id else {}),
                **({"unit_descriptor": unit_desc} if unit_desc is not None else {}),
                **({"attributes": observation.attributes} if observation.attributes else {}),
                **({"role": observation.role} if observation.role else {}),
                "validity": "valid", "evidence": evidence})
        added = [{"observation": observation_id, **self._checked(item, None, observation_id), "continuity": continuity}
                 for observation_id, item, continuity in self._evidence]
        for position, event in enumerate(self._events, 1):
            self._check_event(position, event, refs)
        has_s1_sections = bool(self._calendar_regimes or self._financial_periods or self._legacy_period_attachments)
        has_s2_sections = bool(self._taxonomy_versions or self._taxonomy_version_states
                               or self._classification_assertions or self._entity_annotations)
        has_registry_only = allow_registry_only and bool(
            self._documents or self._candidates or self._candidate_states or self._decision_evidence or has_s2_sections
        )
        has_s1_obs = any(obs.financial_period_id is not None or obs.unit_descriptor is not None for _, obs in self._observations)
        if not self._events and not added and not has_s1_sections and not has_s2_sections and not has_registry_only:
            raise PublicationBuildError("the request publishes nothing and adds no evidence")
        version = CONTRACT_VERSION_V3 if (has_s1_sections or has_s1_obs or has_s2_sections) else CONTRACT_VERSION_V2
        if version == CONTRACT_VERSION_V3:
            missing_fp = [ref for ref, obs in self._observations if not obs.financial_period_id]
            if missing_fp:
                raise PublicationBuildError(
                    f"contract_version 3 observations require financial_period_id (missing on {', '.join(missing_fp)})"
                )
        extra_sections = {k: v for k, v in (
            ("source_documents", list(self._documents.values())), ("decision_evidence", self._decision_evidence),
            ("calendar_regimes", self._calendar_regimes), ("financial_periods", self._financial_periods),
            ("legacy_period_attachments", self._legacy_period_attachments), ("taxonomy_versions", self._taxonomy_versions),
            ("taxonomy_version_states", self._taxonomy_version_states),
            ("classification_assertions", self._classification_assertions), ("entity_annotations", self._entity_annotations),
            ("candidates", self._candidates), ("candidate_states", self._candidate_states),
            ("observations", observations), ("evidence", added), ("validity", self._validity),
            ("public_keys", self._public_keys), ("events", self._events),
        ) if v}
        return {
            "contract_version": version,
            "operation_id": operation_id(*self._operation, self._signature(refs)),
            "actor": {"kind": "extractor", "ref": self._actor_ref},
            **extra_sections,
        }

    def _reporting_currency(self, accession: str | None):
        """What a bare `$`/`¥` resolves to, by the backend's rule (contract v2 section 8.3): the filing's own reporting
        currency, else the issuer's when all its filings with a known currency agree on one. A filing this run does not
        know is left to the backend (`DEFER`)."""
        if not accession or accession not in self._filing_currencies:
            return DEFER
        return reporting_currency(self._filing_currencies[accession], self._filing_currencies.values())

    def _printing_problem(self, payloads: list[dict], observation: Observation) -> str | None:
        """Each record must print the observation's value (contract v2 section 5) and establish its measure and currency
        (section 8.3); the backend checks both too."""
        for payload in payloads:
            filing = self._reporting_currency(payload.get("accession"))
            if problem := printed_value_problem(payload, exact_text(exact(observation.value)), observation.unit,
                                                observation.currency, filing,
                                                unit_descriptor=observation.unit_descriptor):
                return problem
        return None

    def problem_of(self, observation: Observation, documents: tuple[dict, ...] = ()) -> str | None:
        """Why `observation` (with the registrations its evidence cites) would make this request refused, or None: the
        checks `build` runs, for one reading before it joins the request, so one bad reading is held alone instead of
        refusing the whole batch. Nothing is added."""
        saved = dict(self._documents)
        try:
            for document in documents:
                self.register(document)
            payloads = [self._checked(item, observation.company_id, "the reading") for item in observation.evidence]
            if not any(item["completeness"] == "reproducible" for item in payloads):
                return "no reproducible evidence (E-1)"
            return self._printing_problem(payloads, observation)
        except PublicationBuildError as error:
            return str(error)
        finally:
            self._documents = saved

    def _checked(self, evidence: Evidence, company_id: str | None, owner: str) -> dict:
        payload = evidence.payload()
        if problem := evidence_problem(payload):
            raise PublicationBuildError(f"evidence for {owner}: {problem}")
        if payload["kind"] != "derivation" and (payload["completeness"] == "reproducible" or payload.get("document_ref")):
            document = self._documents.get(payload.get("document_ref")) or self._known.get(payload.get("document_ref"))
            if problem := evidence_document_problem(payload, document, company_id):
                raise PublicationBuildError(f"evidence for {owner}: {problem}")
        if payload["kind"] == "derivation":
            self._check_inputs(payload["locator"]["inputs"], owner)
        return payload

    def _check_inputs(self, inputs: list[dict], owner: str) -> None:
        """A derivation input naming this request's event (`#n`) names one that exists; one naming this request's
        observation (`o1`) is that event's observation."""
        refs = {ref for ref, _ in self._observations}
        for item in inputs:
            if (match := _EVENT_REF.match(item["event_id"])) and not 1 <= int(match[1]) <= len(self._events):
                raise PublicationBuildError(f"derivation input {item['name']} of {owner} names event {item['event_id']}, "
                                            "which this request does not hold")
            if match and item["observation_id"] in refs and \
                    self._events[int(match[1]) - 1]["observation"] != item["observation_id"]:
                raise PublicationBuildError(f"derivation input {item['name']} of {owner}: event {item['event_id']} serves "
                                            "another observation")

    def _check_event(self, position: int, event: dict, refs: dict[str, Observation]) -> None:
        observation = refs.get(event["observation"])
        if observation is None:
            return  # an observation recorded earlier: the backend holds its evidence and judges it
        payloads = [item.payload() for item in observation.evidence]
        if not any(item["completeness"] == "reproducible" for item in payloads):
            raise PublicationBuildError(f"{event['type']} of {event['observation']} has no reproducible evidence (E-1)")
        for item in payloads:
            if item["kind"] == "derivation":
                for source in item["locator"]["inputs"]:
                    match = _EVENT_REF.match(source["event_id"])
                    if match and int(match[1]) >= position:
                        raise PublicationBuildError(f"derivation input {source['name']} is served by {source['event_id']},"
                                                    f" which does not come before the derived figure's event #{position}")

    def _signature(self, refs: dict[str, Observation]) -> str:
        """The operation's identity: each event's type and slot (or named observation), and each added evidence record."""
        parts = [f"{event['type']}:{refs[event['observation']].slot if event['observation'] in refs else event['observation']}"
                 for event in self._events]
        parts += [f"evidence:{observation_id}:{sha256_hex(json.dumps(item.payload(), sort_keys=True))}"
                  for observation_id, item, _ in self._evidence]
        for tag, items in (("regime", self._calendar_regimes), ("period", self._financial_periods),
                           ("attach", self._legacy_period_attachments), ("taxv", self._taxonomy_versions),
                           ("taxs", self._taxonomy_version_states), ("cls", self._classification_assertions),
                           ("eann", self._entity_annotations), ("cand", self._candidates),
                           ("cstate", self._candidate_states), ("dev", self._decision_evidence)):
            parts += [f"{tag}:{sha256_hex(json.dumps(item, sort_keys=True))}" for item in items]
        if not parts and self._documents:
            parts += [f"doc:{ref}" for ref in sorted(self._documents)]
        return "|".join(sorted(parts))
