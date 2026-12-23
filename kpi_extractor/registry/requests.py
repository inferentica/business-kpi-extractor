"""Registry sections of an L5 publication request (backend contract: supabase/functions/_shared/quotiva/publication/
contracts.ts, Phase 3 types). Builders only: they shape what the backend checks; they decide nothing.

Quotations (`Quote`) are named in evidence_ids as `"&<ref>"` within the same request. A quotation is `reproducible` only
when the caller reopened its place and read it there (`reopened=True`); otherwise it is `partial` and cannot back a
decision. Decider strings are bound to the authority by the backend: the extractor decides as `resolver:<version>`,
`rule:<id>` or `model:<proposal>`."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field

RESOLVER_VERSION = "p3-1"
DECIDER = f"resolver:{RESOLVER_VERSION}"
_NAMESPACE = uuid.UUID("6f0e3a52-4b49-4c5f-9a3e-7d2f1a0c3b11")
_OPEN_SLUG = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_TAXONOMY_VERSION = re.compile(r"^fdt\.v[0-9]+\.[0-9]+\.[0-9]+([+-][a-z0-9._-]+)?$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

TAXONOMY_VERSION_STATES = frozenset({"active", "deprecated", "superseded"})
CLASSIFICATION_STATUSES = frozenset({"classified", "unclassified", "unresolved", "ambiguous", "out_of_scope"})
CLASSIFICATION_CONFIDENCES = frozenset({"verified_l1", "evidence_supported_l2", "provisional", "unverified"})
REVERSAL_KINDS = frozenset({"quotiva_correction", "interval_split", "issuer_retraction"})
EVIDENCE_TIERS = frozenset({
    "L1_filing_prose_or_table", "L2_table_or_xbrl_locator", "L3_accession_and_locator",
    "L4_derived", "L5_metadata", "L6_label_provisional",
})
EVIDENCE_PRECISIONS = frozenset({"date", "minute", "second", "unknown"})
FDT_V1_FAMILIES = frozenset({
    "revenue", "profitability", "cost_expense", "financial_position",
    "client_assets_and_flows", "cash_flow_and_capital", "business_volume",
    "operating_scale_and_activity", "market_benchmark",
})
QUOTE_KINDS = frozenset({"text", "table", "page", "xbrl"})
QUOTE_PURPOSES = frozenset({
    "old_definition", "new_definition", "relationship", "continuity", "scope",
    "basis", "entity", "conflict", "definition", "classification", "hierarchy",
    "unit", "entity_kind",
})


def is_valid_open_slug(value: str | None) -> bool:
    return isinstance(value, str) and bool(_OPEN_SLUG.fullmatch(value))


def stable_uuid(*parts: str) -> str:
    """A deterministic UUID for a record, so a retried operation sends the same request (I-1)."""
    return str(uuid.uuid5(_NAMESPACE, "|".join(parts)))


def text_block_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Quote:
    """An issuer passage a decision cites (registry.decision_evidence)."""
    ref: str
    company_id: str
    purpose: str                 # old_definition | new_definition | relationship | continuity | scope | basis | entity | conflict | definition | classification | hierarchy | unit | entity_kind
    document_ref: str
    quote: str
    kind: str = "text"           # text | table | page | xbrl
    locator: dict = field(default_factory=dict)
    reopened: bool = False
    reader: str = "registry-quote"
    reader_version: str = RESOLVER_VERSION

    def __post_init__(self) -> None:
        if self.kind not in QUOTE_KINDS:
            raise ValueError(f"unknown quote kind {self.kind!r}")
        if self.purpose not in QUOTE_PURPOSES:
            raise ValueError(f"unknown quote purpose {self.purpose!r}")

    def item(self) -> dict:
        return {"ref": self.ref, "company_id": self.company_id, "kind": self.kind, "purpose": self.purpose,
                "document_ref": self.document_ref, "quote": self.quote, "locator": self.locator,
                "completeness": "reproducible" if self.reopened else "partial",
                "verification": {"reopened": self.reopened, "reader": self.reader},
                "reader": self.reader, "reader_version": self.reader_version}

    @property
    def token(self) -> str:
        return f"&{self.ref}"


# The backend's vocabularies (registry.entities.kind, registry.metrics.measure_type); a reader's word for a kind it
# cannot name more precisely is `other`, and a currency amount is an `amount`.
ENTITY_KINDS = frozenset({"company", "segment", "product", "business_unit", "geography", "service", "customer_group", "channel",
                          "property", "other", "unclassified"})
MEASURE_TYPES = frozenset({"amount", "ratio", "percent", "count", "per_share", "share", "other", "unclassified"})
_KIND_WORDS = {"business": "other"}
_MEASURE_WORDS = {"currency": "amount"}


def entity_kind(kind: str | None) -> str:
    raw = _KIND_WORDS.get(kind or "unclassified", kind or "unclassified")
    if raw in ENTITY_KINDS:
        return raw
    if is_valid_open_slug(raw):
        return "unclassified"
    raise ValueError(f"unknown entity kind {kind!r}")


def measure_type(value: str | None) -> str:
    raw = _MEASURE_WORDS.get(value or "unclassified", value or "unclassified")
    if raw in MEASURE_TYPES:
        return raw
    if is_valid_open_slug(raw):
        return "unclassified"
    raise ValueError(f"unknown measure type {value!r}")


_measure = measure_type


def entity(company_id: str, key: str, kind: str, evidence: list[str], description: str | None = None,
           parent_key: str | None = None) -> dict:
    out = {"company_id": company_id, "entity_key": key, "kind": entity_kind(kind), "evidence_ids": evidence}
    if description:
        out["description"] = description
    if parent_key:
        out["parent_entity_key"] = parent_key
    return out


def metric(company_id: str, key: str, entity_key: str, measure: str, measure_type: str, evidence: list[str],
           description: str | None = None) -> dict:
    out = {"company_id": company_id, "metric_key": key, "entity_key": entity_key, "measure": measure,
           "measure_type": _measure(measure_type), "evidence_ids": evidence}
    if description:
        out["description"] = description
    return out


def link(company_id: str, group_key: str, kpi_key: str, metric_key: str, status: str, evidence: list[str],
         definition_ref: str | None = None, basis_ref: str | None = None, effective_from: dict | None = None,
         effective_to: dict | None = None, decided_by: str = DECIDER, classification: str | None = None) -> dict:
    out = {"link_id": stable_uuid(company_id, "link", group_key, kpi_key, metric_key, status, str(effective_from)),
           "company_id": company_id, "group_key": group_key, "kpi_key": kpi_key, "metric_key": metric_key,
           "status": status, "evidence_ids": evidence, "decided_by": decided_by}
    for name, value in (("definition_ref", definition_ref), ("basis_ref", basis_ref), ("effective_from", effective_from),
                        ("effective_to", effective_to), ("classification", classification)):
        if value is not None:
            out[name] = value
    return out


def relationship(company_id: str, type_: str, from_series: list[tuple[str, str]], to_series: list[tuple[str, str]],
                 evidence: list[str], effective_from: dict | None = None, effective_to: dict | None = None,
                 decided_by: str = DECIDER, decision: dict | None = None, from_entities: list[str] = (),
                 to_entities: list[str] = (), context: dict | None = None) -> dict:
    series = lambda pairs: [{"group_key": g, "kpi_key": k} for g, k in pairs]  # noqa: E731
    out = {"relationship_id": stable_uuid(company_id, "rel", type_, str(from_series), str(to_series), str(effective_from),
                                          ",".join(from_entities), ",".join(to_entities)),
           "type": type_, "company_id": company_id, "from_series": series(from_series), "to_series": series(to_series),
           "evidence_ids": evidence, "decided_by": decided_by, "rule_version": RESOLVER_VERSION}
    for name, value in (("effective_from", effective_from), ("effective_to", effective_to), ("decision", decision),
                        ("context", context)):
        if value is not None:
            out[name] = value
    if from_entities:
        out["from_entities"] = list(from_entities)
    if to_entities:
        out["to_entities"] = list(to_entities)
    return out


def candidate(company_id: str, kind: str, signature: dict, document_ref: str | None = None, summary: dict | None = None,
              ref: str | None = None, evidence_ids: list[str] | tuple[str, ...] | None = None) -> dict:
    out = {"company_id": company_id, "kind": kind, "signature": signature}
    for name, value in (("document_ref", document_ref), ("summary", summary), ("ref", ref)):
        if value is not None:
            out[name] = value
    if evidence_ids:
        out["evidence_ids"] = list(evidence_ids)
    return out


def with_quotes(request: dict, quotes: list[Quote], documents: list[dict] = ()) -> dict:
    """The request with these quotations (and the documents they cite) recorded in the same batch."""
    out = dict(request)
    known = {d["document_ref"] for d in out.get("source_documents") or []}
    out["source_documents"] = list(out.get("source_documents") or []) + [d for d in documents if d["document_ref"] not in known]
    out["decision_evidence"] = list(out.get("decision_evidence") or []) + [q.item() for q in quotes]
    return out


# --- FDT-S2 builders (taxonomy versions, classification assertions, entity annotations) -------------------------------

def _check_paired_precision(known_from: str | None, precision: str | None, zone: str | None, label: str) -> None:
    if precision is not None and precision not in EVIDENCE_PRECISIONS:
        raise ValueError(f"{label} precision must be one of {sorted(EVIDENCE_PRECISIONS)}, got {precision!r}")
    is_unknown = (precision or "unknown") == "unknown"
    if is_unknown != (known_from is None):
        raise ValueError(f"{label}: precision='unknown' (or None) requires known_from=None, and vice versa")
    if precision == "date" and not (zone and zone.strip()):
        raise ValueError(f"{label}: precision='date' requires non-empty timezone")


def taxonomy_version(version: str, manifest_json: dict, approved_by: str,
                     evidence_ids: list[str] | tuple[str, ...] = (), *, manifest_sha256: str | None = None) -> dict:
    """Build an immutable `registry.taxonomy_versions` entry (owner-only authority)."""
    if not _TAXONOMY_VERSION.fullmatch(version or ""):
        raise ValueError(f"invalid taxonomy_version {version!r}")
    if not isinstance(manifest_json, dict):
        raise ValueError("manifest_json must be an object")
    if not isinstance(approved_by, str) or not approved_by.startswith("owner:"):
        raise ValueError(f"taxonomy_version approved_by must start with 'owner:', got {approved_by!r}")
    digest = manifest_sha256 or hashlib.sha256(
        json.dumps(manifest_json, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    if not _SHA256.fullmatch(digest):
        raise ValueError(f"invalid manifest_sha256 {digest!r}")
    return {"taxonomy_version": version, "manifest_sha256": digest, "manifest_json": dict(manifest_json),
            "approved_by": approved_by, "evidence_ids": list(evidence_ids)}


def taxonomy_version_state(version: str, state: str, authority: str, *, superseded_by: str | None = None,
                           reason: str | None = None, evidence_ids: list[str] | tuple[str, ...] = (),
                           reverses: str | None = None, record_id: str | None = None) -> dict:
    """Build an append-only `registry.taxonomy_version_states` entry (owner-only authority)."""
    if not _TAXONOMY_VERSION.fullmatch(version or ""):
        raise ValueError(f"invalid taxonomy_version {version!r}")
    if state not in TAXONOMY_VERSION_STATES:
        raise ValueError(f"invalid taxonomy_version state {state!r}")
    if not isinstance(authority, str) or not authority.startswith("owner:"):
        raise ValueError(f"taxonomy_version_state authority must start with 'owner:', got {authority!r}")
    if state == "superseded" and not superseded_by:
        raise ValueError("state='superseded' requires superseded_by")
    if state != "superseded" and superseded_by is not None:
        raise ValueError("superseded_by is allowed only when state='superseded'")
    if superseded_by == version:
        raise ValueError("taxonomy_version cannot supersede itself")
    rid = record_id or stable_uuid("taxonomy_state", version, state, authority, str(superseded_by), str(reverses))
    if reverses == rid:
        raise ValueError("taxonomy_version_state cannot reverse itself")
    out: dict = {"record_id": rid, "taxonomy_version": version, "state": state,
                 "authority": authority, "evidence_ids": list(evidence_ids)}
    for key, val in (("superseded_by", superseded_by), ("reason", reason), ("reverses", reverses)):
        if val is not None:
            out[key] = val
    return out


def classification_assertion(
    company_id: str, metric_ref: str, taxonomy_version_id: str, classification_status: str,
    classification_confidence: str, decided_by: str, classified_at: str, *,
    primary_measure_family: str | None = None, measure_subtype: str | None = None,
    is_cross_family: bool = False, related_families: list[str] | tuple[str, ...] = (),
    unclassified_reason: str | None = None, semantic_attributes: dict | None = None,
    evidence_ids: list[str] | tuple[str, ...] = (), evidence_tier: str | None = None,
    evidence_known_from: str | None = None, evidence_known_from_precision: str | None = None,
    evidence_known_from_zone: str | None = None, definition_ref: str | None = None,
    basis_ref: str | None = None, effective_from: dict | None = None, effective_to: dict | None = None,
    supersedes_assertion_id: str | None = None, reverses: str | None = None,
    reversal_kind: str | None = None, reversal_reason: str | None = None,
    assertion_id: str | None = None, is_metric_key: bool = False,
) -> dict:
    """Build an append-only `registry.classification_assertions` entry enforcing FDT-S2 CHECK invariants."""
    if classification_status not in CLASSIFICATION_STATUSES:
        raise ValueError(f"invalid classification_status {classification_status!r}")
    if classification_confidence not in CLASSIFICATION_CONFIDENCES:
        raise ValueError(f"invalid classification_confidence {classification_confidence!r}")
    if not isinstance(decided_by, str) or not decided_by.strip():
        raise ValueError("decided_by must be non-empty")
    if evidence_tier is not None and evidence_tier not in EVIDENCE_TIERS:
        raise ValueError(f"invalid evidence_tier {evidence_tier!r}")
    if reverses is not None and supersedes_assertion_id is not None:
        raise ValueError("cannot set both reverses and supersedes_assertion_id")
    if (reverses is not None) != (reversal_kind is not None):
        raise ValueError("reverses and reversal_kind must be supplied together")
    if (reverses is not None) != bool(reversal_reason and reversal_reason.strip()):
        raise ValueError("reverses requires non-empty reversal_reason")
    if reversal_kind is not None and reversal_kind not in REVERSAL_KINDS:
        raise ValueError(f"invalid reversal_kind {reversal_kind!r}")
    rel = list(related_families)
    if primary_measure_family is not None:
        if primary_measure_family == "unclassified" or not is_valid_open_slug(primary_measure_family):
            raise ValueError(f"invalid primary_measure_family {primary_measure_family!r}")
    if measure_subtype is not None and not is_valid_open_slug(measure_subtype):
        raise ValueError(f"invalid measure_subtype {measure_subtype!r}")
    if reverses is not None:
        if primary_measure_family is not None or rel or is_cross_family:
            raise ValueError("reversal assertion must have null primary_measure_family and empty related_families")
    else:
        if classification_status != "classified":
            if primary_measure_family is not None:
                raise ValueError("non-classified assertion must have primary_measure_family=None")
            if not (unclassified_reason and unclassified_reason.strip()):
                raise ValueError("non-classified assertion requires non-empty unclassified_reason")
        elif is_cross_family:
            if len(rel) < 2:
                raise ValueError("is_cross_family=True requires at least 2 related_families")
        elif primary_measure_family is None or rel:
            raise ValueError("classified single-family assertion requires primary_measure_family and empty related_families")
    _check_paired_precision(evidence_known_from, evidence_known_from_precision, evidence_known_from_zone, "classification_assertion")
    aid = assertion_id or stable_uuid(
        company_id, "class_assertion", metric_ref, taxonomy_version_id, classification_status,
        str(primary_measure_family), str(definition_ref), str(basis_ref), str(effective_from),
        str(supersedes_assertion_id), str(reverses), classified_at,
    )
    if aid in (reverses, supersedes_assertion_id):
        raise ValueError("classification_assertion cannot reference itself")
    out: dict = {
        "assertion_id": aid, "company_id": company_id,
        ("metric_key" if is_metric_key else "metric_id"): metric_ref,
        "taxonomy_version": taxonomy_version_id,
        "classification_status": classification_status,
        "classification_confidence": classification_confidence,
        "is_cross_family": bool(is_cross_family),
        "related_families": rel,
        "semantic_attributes": dict(semantic_attributes or {}),
        "evidence_ids": list(evidence_ids),
        "decided_by": decided_by,
        "classified_at": classified_at,
    }
    for key, val in (
        ("definition_ref", definition_ref), ("basis_ref", basis_ref),
        ("effective_from", effective_from), ("effective_to", effective_to),
        ("primary_measure_family", primary_measure_family), ("measure_subtype", measure_subtype),
        ("unclassified_reason", unclassified_reason), ("evidence_tier", evidence_tier),
        ("evidence_known_from", evidence_known_from),
        ("evidence_known_from_precision", evidence_known_from_precision),
        ("evidence_known_from_zone", evidence_known_from_zone),
        ("supersedes_assertion_id", supersedes_assertion_id),
        ("reverses", reverses), ("reversal_kind", reversal_kind), ("reversal_reason", reversal_reason),
    ):
        if val is not None:
            out[key] = val
    return out


def entity_annotation(
    company_id: str, entity_ref: str, entity_scope_code: str | None, decided_by: str, *,
    taxonomy_version_id: str | None = None, effective_from: dict | None = None, effective_to: dict | None = None,
    known_from: str | None = None, known_from_precision: str | None = None, known_from_zone: str | None = None,
    evidence_ids: list[str] | tuple[str, ...] = (), supersedes_annotation_id: str | None = None,
    reverses: str | None = None, reversal_kind: str | None = None, reversal_reason: str | None = None,
    annotation_id: str | None = None, is_entity_key: bool = False,
) -> dict:
    """Build an append-only `registry.entity_annotations` entry (normal scope or reversal marker)."""
    if not isinstance(decided_by, str) or not decided_by.strip():
        raise ValueError("decided_by must be non-empty")
    if reverses is not None and supersedes_annotation_id is not None:
        raise ValueError("cannot set both reverses and supersedes_annotation_id")
    if (reverses is not None) != (reversal_kind is not None):
        raise ValueError("reverses and reversal_kind must be supplied together")
    if (reverses is not None) != bool(reversal_reason and reversal_reason.strip()):
        raise ValueError("reverses requires non-empty reversal_reason")
    if reversal_kind is not None and reversal_kind not in REVERSAL_KINDS:
        raise ValueError(f"invalid reversal_kind {reversal_kind!r}")
    if reverses is None:
        if not is_valid_open_slug(entity_scope_code):
            raise ValueError(f"invalid entity_scope_code {entity_scope_code!r}")
    elif entity_scope_code is not None:
        raise ValueError("entity_scope_code must be None on a reversal annotation")
    _check_paired_precision(known_from, known_from_precision, known_from_zone, "entity_annotation")
    aid = annotation_id or stable_uuid(
        company_id, "entity_annotation", entity_ref, str(entity_scope_code),
        str(effective_from), str(supersedes_annotation_id), str(reverses),
    )
    if aid in (reverses, supersedes_annotation_id):
        raise ValueError("entity_annotation cannot reference itself")
    out: dict = {
        "annotation_id": aid, "company_id": company_id,
        ("entity_key" if is_entity_key else "entity_id"): entity_ref,
        "evidence_ids": list(evidence_ids),
        "decided_by": decided_by,
    }
    if entity_scope_code is not None:
        out["entity_scope_code"] = entity_scope_code
    for key, val in (
        ("taxonomy_version", taxonomy_version_id), ("effective_from", effective_from), ("effective_to", effective_to),
        ("known_from", known_from), ("known_from_precision", known_from_precision), ("known_from_zone", known_from_zone),
        ("supersedes_annotation_id", supersedes_annotation_id), ("reverses", reverses),
        ("reversal_kind", reversal_kind), ("reversal_reason", reversal_reason),
    ):
        if val is not None:
            out[key] = val
    return out


def validate_s2_section_item(kind: str, item: dict) -> dict:
    """Validate and copy an S2 request section item before adding to `PublicationRequest`."""
    if not isinstance(item, dict):
        raise ValueError(f"{kind} item must be a dict")
    if kind == "taxonomy_version":
        return taxonomy_version(item["taxonomy_version"], item["manifest_json"], item["approved_by"],
                                item.get("evidence_ids") or (), manifest_sha256=item.get("manifest_sha256"))
    if kind == "taxonomy_version_state":
        return taxonomy_version_state(item["taxonomy_version"], item["state"], item["authority"],
                                      superseded_by=item.get("superseded_by"), reason=item.get("reason"),
                                      evidence_ids=item.get("evidence_ids") or (), reverses=item.get("reverses"),
                                      record_id=item.get("record_id"))
    if kind == "classification_assertion":
        is_key = "metric_key" in item and "metric_id" not in item
        ref = item["metric_key"] if is_key else item["metric_id"]
        return classification_assertion(
            item["company_id"], ref, item["taxonomy_version"], item["classification_status"],
            item["classification_confidence"], item["decided_by"], item["classified_at"],
            primary_measure_family=item.get("primary_measure_family"), measure_subtype=item.get("measure_subtype"),
            is_cross_family=bool(item.get("is_cross_family", False)),
            related_families=item.get("related_families") or (),
            unclassified_reason=item.get("unclassified_reason"),
            semantic_attributes=item.get("semantic_attributes"),
            evidence_ids=item.get("evidence_ids") or (), evidence_tier=item.get("evidence_tier"),
            evidence_known_from=item.get("evidence_known_from"),
            evidence_known_from_precision=item.get("evidence_known_from_precision"),
            evidence_known_from_zone=item.get("evidence_known_from_zone"),
            definition_ref=item.get("definition_ref"), basis_ref=item.get("basis_ref"),
            effective_from=item.get("effective_from"), effective_to=item.get("effective_to"),
            supersedes_assertion_id=item.get("supersedes_assertion_id"), reverses=item.get("reverses"),
            reversal_kind=item.get("reversal_kind"), reversal_reason=item.get("reversal_reason"),
            assertion_id=item.get("assertion_id"), is_metric_key=is_key,
        )
    if kind == "entity_annotation":
        is_key = "entity_key" in item and "entity_id" not in item
        ref = item["entity_key"] if is_key else item["entity_id"]
        return entity_annotation(
            item["company_id"], ref, item.get("entity_scope_code"), item["decided_by"],
            taxonomy_version_id=item.get("taxonomy_version"),
            effective_from=item.get("effective_from"), effective_to=item.get("effective_to"),
            known_from=item.get("known_from"), known_from_precision=item.get("known_from_precision"),
            known_from_zone=item.get("known_from_zone"), evidence_ids=item.get("evidence_ids") or (),
            supersedes_annotation_id=item.get("supersedes_annotation_id"), reverses=item.get("reverses"),
            reversal_kind=item.get("reversal_kind"), reversal_reason=item.get("reversal_reason"),
            annotation_id=item.get("annotation_id"), is_entity_key=is_key,
        )
    raise ValueError(f"unknown S2 section kind {kind!r}")
