"""FDT-S3 registry & publication request builders (backend contract: `quotiva-v2-fdt-semantic-and-physical-contracts.md`
§3.1–3.3, §4). Builders shape payloads and mirror Backend SQL CHECK constraints; they decide nothing.

Re-exported cleanly from `kpi_extractor.registry.requests`.
"""
from __future__ import annotations

import hashlib
import json

from ._primitives import (
    FDT_V1_FAMILIES,
    REVERSAL_KINDS,
    _UUID,
    _check_paired_precision,
    is_valid_open_slug,
    stable_uuid,
)

EDGE_ORIGINS = frozenset({"initial", "restructuring", "correction"})
GROUP_FAMILY_CONSTRAINTS = FDT_V1_FAMILIES | frozenset({"mixed_container", "unclassified"})
ADDITIVITIES = frozenset({"additive_breakdown", "non_additive_breakdown", "mixed_hierarchical"})
CONSTRAINT_REFINEMENT_KINDS = frozenset({"initial", "knowledge_refinement", "structural_reclassification"})
PARENT_KINDS = frozenset({"metric", "statement_anchor", "unresolved"})
FRAMEWORK_RELATIONSHIP_TYPES = frozenset({
    "complete_partition", "partial_subset", "ex_corporate_unallocated",
    "unconsolidated_subset", "supporting_detail",
})
COMPLETENESS_SCOPES = frozenset({
    "complete_parent", "partial_subset", "ex_corporate", "non_exhaustive_highlights", "unknown",
})
_STATEMENT_ANCHOR_FIELDS = ("statement", "line_key", "scope")


def _is_uuid(value: object) -> bool:
    return isinstance(value, str) and bool(_UUID.fullmatch(value))


def _check_uuid_opt(value: str | None, field_name: str, label: str) -> None:
    if value is not None and not _is_uuid(value):
        raise ValueError(f"{label}: invalid {field_name} UUID {value!r}")


def _canon_period(period: dict | None) -> str:
    return json.dumps(period, sort_keys=True) if period is not None else "None"


def _check_reversal(reverses: str | None, supersedes: str | None, reversal_kind: str | None,
                    reversal_reason: str | None, label: str) -> None:
    _check_uuid_opt(reverses, "reverses", label)
    _check_uuid_opt(supersedes, "supersedes", label)
    if reverses is not None and supersedes is not None:
        raise ValueError(f"{label}: cannot set both reverses and supersedes")
    if (reverses is not None) != (reversal_kind is not None):
        raise ValueError(f"{label}: reverses and reversal_kind must be supplied together")
    if (reverses is not None) != bool(reversal_reason and reversal_reason.strip()):
        raise ValueError(f"{label}: reverses requires non-empty reversal_reason")
    if reversal_kind is not None and reversal_kind not in REVERSAL_KINDS:
        raise ValueError(f"{label}: invalid reversal_kind {reversal_kind!r}")


def _check_decider(decided_by: str, label: str) -> None:
    if not isinstance(decided_by, str) or not decided_by.strip():
        raise ValueError(f"{label}: decided_by must be non-empty")


def _check_statement_anchor(anchor: object) -> dict:
    if not isinstance(anchor, dict):
        raise ValueError("parent_statement_anchor must be a dict")
    for key in _STATEMENT_ANCHOR_FIELDS:
        val = anchor.get(key)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"parent_statement_anchor.{key} must be a non-empty string")
    return dict(anchor)


def validate_dimension_members(dimension_members: dict) -> dict[str, str]:
    """Validate a non-empty mapping of open-slug axis -> open-slug member value."""
    if not isinstance(dimension_members, dict) or not dimension_members:
        raise ValueError("dimension_members must be a non-empty dict")
    out: dict[str, str] = {}
    for axis, member in dimension_members.items():
        if not is_valid_open_slug(axis):
            raise ValueError(f"invalid dimension axis slug {axis!r}")
        if not is_valid_open_slug(member):
            raise ValueError(f"invalid dimension member slug {member!r} for axis {axis!r}")
        out[axis] = member
    return out


def entity_hierarchy_edge(
    company_id: str,
    child_entity_ref: str,
    parent_entity_ref: str | None,
    decided_by: str,
    *,
    edge_origin: str | None = "initial",
    relationship_id: str | None = None,
    effective_from: dict | None = None,
    effective_to: dict | None = None,
    known_from: str | None = None,
    known_from_precision: str | None = None,
    known_from_zone: str | None = None,
    evidence_ids: list[str] | tuple[str, ...] = (),
    supersedes_edge_id: str | None = None,
    reverses: str | None = None,
    reversal_kind: str | None = None,
    reversal_reason: str | None = None,
    edge_id: str | None = None,
    is_child_key: bool = False,
    is_parent_key: bool = False,
) -> dict:
    """Build an append-only `registry.entity_hierarchy_edges` entry (normal edge or reversal marker)."""
    _check_decider(decided_by, "entity_hierarchy_edge")
    if not isinstance(child_entity_ref, str) or not child_entity_ref.strip():
        raise ValueError("entity_hierarchy_edge: child_entity_ref must be non-empty")
    if parent_entity_ref is not None and is_child_key == is_parent_key and child_entity_ref == parent_entity_ref:
        raise ValueError("entity_hierarchy_edge: child entity cannot be its own parent")
    _check_reversal(reverses, supersedes_edge_id, reversal_kind, reversal_reason, "entity_hierarchy_edge")
    _check_uuid_opt(edge_id, "edge_id", "entity_hierarchy_edge")
    _check_uuid_opt(relationship_id, "relationship_id", "entity_hierarchy_edge")
    eff_origin = ("correction" if edge_origin is None else edge_origin) if reverses is not None else edge_origin
    if eff_origin not in EDGE_ORIGINS:
        raise ValueError(f"entity_hierarchy_edge: invalid edge_origin {eff_origin!r}")
    if reverses is None and eff_origin == "restructuring" and not _is_uuid(relationship_id):
        raise ValueError("entity_hierarchy_edge: edge_origin='restructuring' requires a valid UUID relationship_id")
    _check_paired_precision(known_from, known_from_precision, known_from_zone, "entity_hierarchy_edge")
    eid = edge_id or stable_uuid(
        company_id, "entity_hierarchy_edge", child_entity_ref, str(parent_entity_ref),
        str(eff_origin), str(relationship_id), _canon_period(effective_from), _canon_period(effective_to),
        str(supersedes_edge_id), str(reverses),
    )
    if eid in (reverses, supersedes_edge_id):
        raise ValueError("entity_hierarchy_edge cannot reference itself")
    out: dict = {
        "edge_id": eid,
        "company_id": company_id,
        ("child_entity_key" if is_child_key else "child_entity_id"): child_entity_ref,
        "edge_origin": eff_origin,
        "evidence_ids": list(evidence_ids),
        "decided_by": decided_by,
    }
    if parent_entity_ref is not None:
        out["parent_entity_key" if is_parent_key else "parent_entity_id"] = parent_entity_ref
    for key, val in (
        ("relationship_id", relationship_id),
        ("effective_from", effective_from), ("effective_to", effective_to),
        ("known_from", known_from), ("known_from_precision", known_from_precision),
        ("known_from_zone", known_from_zone), ("supersedes_edge_id", supersedes_edge_id),
        ("reverses", reverses), ("reversal_kind", reversal_kind), ("reversal_reason", reversal_reason),
    ):
        if val is not None:
            out[key] = val
    return out


def analytical_group_constraint(
    company_id: str,
    analytical_group_ref: str,
    family_constraint: str | None,
    additivity: str | None,
    decided_by: str,
    *,
    refinement_kind: str | None = "initial",
    analytical_dimensions: list[str] | tuple[str, ...] = (),
    taxonomy_version_id: str | None = None,
    effective_from: dict | None = None,
    effective_to: dict | None = None,
    known_from: str | None = None,
    known_from_precision: str | None = None,
    known_from_zone: str | None = None,
    classified_at: str | None = None,
    evidence_ids: list[str] | tuple[str, ...] = (),
    supersedes_constraint_id: str | None = None,
    reverses: str | None = None,
    reversal_kind: str | None = None,
    reversal_reason: str | None = None,
    constraint_id: str | None = None,
    is_group_key: bool = False,
) -> dict:
    """Build an append-only `registry.analytical_group_constraints` entry (normal constraint or reversal marker)."""
    _check_decider(decided_by, "analytical_group_constraint")
    if not isinstance(analytical_group_ref, str) or not analytical_group_ref.strip():
        raise ValueError("analytical_group_constraint: analytical_group_ref must be non-empty")
    _check_reversal(reverses, supersedes_constraint_id, reversal_kind, reversal_reason, "analytical_group_constraint")
    _check_uuid_opt(constraint_id, "constraint_id", "analytical_group_constraint")
    if isinstance(analytical_dimensions, (str, bytes)) or not isinstance(analytical_dimensions, (list, tuple)):
        raise ValueError("analytical_group_constraint: analytical_dimensions must be a list or tuple of slugs")
    dims = list(analytical_dimensions)
    for slug in dims:
        if not is_valid_open_slug(slug):
            raise ValueError(f"analytical_group_constraint: invalid dimension slug {slug!r}")
    if len(set(dims)) != len(dims):
        raise ValueError("analytical_group_constraint: duplicate entries in analytical_dimensions")
    if reverses is None:
        if family_constraint not in GROUP_FAMILY_CONSTRAINTS:
            raise ValueError(f"analytical_group_constraint: invalid family_constraint {family_constraint!r}")
        if additivity not in ADDITIVITIES:
            raise ValueError(f"analytical_group_constraint: invalid additivity {additivity!r}")
        if refinement_kind not in CONSTRAINT_REFINEMENT_KINDS:
            raise ValueError(f"analytical_group_constraint: invalid refinement_kind {refinement_kind!r}")
        if family_constraint == "mixed_container" and additivity != "non_additive_breakdown":
            raise ValueError("analytical_group_constraint: mixed_container requires additivity='non_additive_breakdown'")
    else:
        if family_constraint is not None or additivity is not None or dims:
            raise ValueError("analytical_group_constraint: reversal must have family_constraint=None, additivity=None, and empty analytical_dimensions")
        if refinement_kind is not None and refinement_kind not in CONSTRAINT_REFINEMENT_KINDS:
            raise ValueError(f"analytical_group_constraint: invalid refinement_kind {refinement_kind!r}")
    _check_paired_precision(known_from, known_from_precision, known_from_zone, "analytical_group_constraint")
    cid = constraint_id or stable_uuid(
        company_id, "analytical_group_constraint", analytical_group_ref, str(family_constraint),
        str(additivity), str(refinement_kind), ",".join(dims), _canon_period(effective_from),
        _canon_period(effective_to), str(supersedes_constraint_id), str(reverses),
    )
    if cid in (reverses, supersedes_constraint_id):
        raise ValueError("analytical_group_constraint cannot reference itself")
    out: dict = {
        "constraint_id": cid,
        "company_id": company_id,
        ("analytical_group_key" if is_group_key else "analytical_group_id"): analytical_group_ref,
        "analytical_dimensions": dims,
        "evidence_ids": list(evidence_ids),
        "decided_by": decided_by,
    }
    for key, val in (
        ("family_constraint", family_constraint), ("additivity", additivity),
        ("refinement_kind", refinement_kind), ("taxonomy_version", taxonomy_version_id),
        ("effective_from", effective_from), ("effective_to", effective_to),
        ("known_from", known_from), ("known_from_precision", known_from_precision),
        ("known_from_zone", known_from_zone), ("classified_at", classified_at),
        ("supersedes_constraint_id", supersedes_constraint_id),
        ("reverses", reverses), ("reversal_kind", reversal_kind), ("reversal_reason", reversal_reason),
    ):
        if val is not None:
            out[key] = val
    return out


def framework_parent(
    company_id: str,
    basis_ref: str,
    parent_kind: str | None,
    relationship_type: str | None,
    completeness_scope: str | None,
    decided_by: str,
    *,
    parent_metric_ref: str | None = None,
    is_metric_key: bool = False,
    parent_definition_ref: str | None = None,
    parent_basis_ref: str | None = None,
    parent_statement_anchor: dict | None = None,
    effective_from: dict | None = None,
    effective_to: dict | None = None,
    known_from: str | None = None,
    known_from_precision: str | None = None,
    known_from_zone: str | None = None,
    evidence_ids: list[str] | tuple[str, ...] = (),
    supersedes_record_id: str | None = None,
    reverses: str | None = None,
    reversal_kind: str | None = None,
    reversal_reason: str | None = None,
    record_id: str | None = None,
) -> dict:
    """Build an append-only `publication.framework_parents` entry enforcing Backend XOR CHECKs."""
    _check_decider(decided_by, "framework_parent")
    if not isinstance(basis_ref, str) or not basis_ref.strip():
        raise ValueError("framework_parent: basis_ref must be non-empty")
    _check_reversal(reverses, supersedes_record_id, reversal_kind, reversal_reason, "framework_parent")
    _check_uuid_opt(record_id, "record_id", "framework_parent")
    anchor_copy: dict | None = None
    if reverses is None:
        if parent_kind not in PARENT_KINDS:
            raise ValueError(f"framework_parent: invalid parent_kind {parent_kind!r}")
        if relationship_type not in FRAMEWORK_RELATIONSHIP_TYPES:
            raise ValueError(f"framework_parent: invalid relationship_type {relationship_type!r}")
        if completeness_scope not in COMPLETENESS_SCOPES:
            raise ValueError(f"framework_parent: invalid completeness_scope {completeness_scope!r}")
        if (parent_kind == "metric") != (parent_metric_ref is not None):
            raise ValueError("framework_parent: parent_kind='metric' requires parent_metric_ref (and vice versa)")
        if (parent_kind == "statement_anchor") != (parent_statement_anchor is not None):
            raise ValueError("framework_parent: parent_kind='statement_anchor' requires parent_statement_anchor (and vice versa)")
        if parent_statement_anchor is not None:
            anchor_copy = _check_statement_anchor(parent_statement_anchor)
        if parent_kind != "metric" and (parent_definition_ref is not None or parent_basis_ref is not None):
            raise ValueError("framework_parent: parent_definition_ref/parent_basis_ref allowed only when parent_kind='metric'")
    else:
        if (parent_kind is not None or parent_metric_ref is not None or parent_statement_anchor is not None
                or relationship_type is not None or completeness_scope is not None):
            raise ValueError("framework_parent: reversal must have null parent_kind, relationship_type, completeness_scope, parent_metric_ref, and parent_statement_anchor")
        if parent_definition_ref is not None or parent_basis_ref is not None:
            raise ValueError("framework_parent: reversal cannot carry parent_definition_ref or parent_basis_ref")
    _check_paired_precision(known_from, known_from_precision, known_from_zone, "framework_parent")
    anchor_sig = json.dumps(anchor_copy, sort_keys=True) if anchor_copy is not None else ""
    rid = record_id or stable_uuid(
        company_id, "framework_parent", basis_ref, str(parent_kind), str(parent_metric_ref),
        str(parent_definition_ref), str(parent_basis_ref), anchor_sig, str(relationship_type),
        str(completeness_scope), _canon_period(effective_from), _canon_period(effective_to),
        str(supersedes_record_id), str(reverses),
    )
    if rid in (reverses, supersedes_record_id):
        raise ValueError("framework_parent cannot reference itself")
    out: dict = {
        "record_id": rid,
        "company_id": company_id,
        "basis_ref": basis_ref,
        "evidence_ids": list(evidence_ids),
        "decided_by": decided_by,
    }
    if parent_metric_ref is not None:
        out["parent_metric_key" if is_metric_key else "parent_metric_id"] = parent_metric_ref
    for key, val in (
        ("parent_kind", parent_kind), ("relationship_type", relationship_type),
        ("completeness_scope", completeness_scope), ("parent_definition_ref", parent_definition_ref),
        ("parent_basis_ref", parent_basis_ref), ("parent_statement_anchor", anchor_copy),
        ("effective_from", effective_from), ("effective_to", effective_to),
        ("known_from", known_from), ("known_from_precision", known_from_precision),
        ("known_from_zone", known_from_zone), ("supersedes_record_id", supersedes_record_id),
        ("reverses", reverses), ("reversal_kind", reversal_kind), ("reversal_reason", reversal_reason),
    ):
        if val is not None:
            out[key] = val
    return out


def validate_s3_section_item(kind: str, item: dict) -> dict:
    """Validate and copy an S3 request section item before adding to `PublicationRequest`."""
    if not isinstance(item, dict):
        raise ValueError(f"{kind} item must be a dict")
    if kind == "entity_hierarchy_edge":
        is_child_key = item.get("child_entity_key") is not None and item.get("child_entity_id") is None
        child_ref = item.get("child_entity_key") if is_child_key else item.get("child_entity_id")
        is_parent_key = item.get("parent_entity_key") is not None and item.get("parent_entity_id") is None
        parent_ref = item.get("parent_entity_key") if is_parent_key else item.get("parent_entity_id")
        default_origin = "correction" if item.get("reverses") is not None else "initial"
        return entity_hierarchy_edge(
            item["company_id"], child_ref, parent_ref, item["decided_by"],
            edge_origin=item.get("edge_origin", default_origin),
            relationship_id=item.get("relationship_id"),
            effective_from=item.get("effective_from"), effective_to=item.get("effective_to"),
            known_from=item.get("known_from"), known_from_precision=item.get("known_from_precision"),
            known_from_zone=item.get("known_from_zone"), evidence_ids=item.get("evidence_ids") or (),
            supersedes_edge_id=item.get("supersedes_edge_id"), reverses=item.get("reverses"),
            reversal_kind=item.get("reversal_kind"), reversal_reason=item.get("reversal_reason"),
            edge_id=item.get("edge_id"), is_child_key=is_child_key, is_parent_key=is_parent_key,
        )
    if kind == "analytical_group_constraint":
        is_group_key = item.get("analytical_group_key") is not None and item.get("analytical_group_id") is None
        group_ref = item.get("analytical_group_key") if is_group_key else item.get("analytical_group_id")
        return analytical_group_constraint(
            item["company_id"], group_ref, item.get("family_constraint"), item.get("additivity"), item["decided_by"],
            refinement_kind=item.get("refinement_kind", "initial") if item.get("reverses") is None else item.get("refinement_kind"),
            analytical_dimensions=item.get("analytical_dimensions") or (),
            taxonomy_version_id=item.get("taxonomy_version"),
            effective_from=item.get("effective_from"), effective_to=item.get("effective_to"),
            known_from=item.get("known_from"), known_from_precision=item.get("known_from_precision"),
            known_from_zone=item.get("known_from_zone"), classified_at=item.get("classified_at"),
            evidence_ids=item.get("evidence_ids") or (),
            supersedes_constraint_id=item.get("supersedes_constraint_id"), reverses=item.get("reverses"),
            reversal_kind=item.get("reversal_kind"), reversal_reason=item.get("reversal_reason"),
            constraint_id=item.get("constraint_id"), is_group_key=is_group_key,
        )
    if kind == "framework_parent":
        is_metric_key = item.get("parent_metric_key") is not None and item.get("parent_metric_id") is None
        metric_ref = item.get("parent_metric_key") if is_metric_key else item.get("parent_metric_id")
        return framework_parent(
            item["company_id"], item["basis_ref"], item.get("parent_kind"),
            item.get("relationship_type"), item.get("completeness_scope"), item["decided_by"],
            parent_metric_ref=metric_ref, is_metric_key=is_metric_key,
            parent_definition_ref=item.get("parent_definition_ref"),
            parent_basis_ref=item.get("parent_basis_ref"),
            parent_statement_anchor=item.get("parent_statement_anchor"),
            effective_from=item.get("effective_from"), effective_to=item.get("effective_to"),
            known_from=item.get("known_from"), known_from_precision=item.get("known_from_precision"),
            known_from_zone=item.get("known_from_zone"), evidence_ids=item.get("evidence_ids") or (),
            supersedes_record_id=item.get("supersedes_record_id"), reverses=item.get("reverses"),
            reversal_kind=item.get("reversal_kind"), reversal_reason=item.get("reversal_reason"),
            record_id=item.get("record_id"),
        )
    raise ValueError(f"unknown S3 section kind {kind!r}")


def section_signature_parts(tagged_sections: tuple[tuple[str, list[dict]], ...]) -> list[str]:
    """Deterministic SHA-256 signature fragments for registry/publication request sections."""
    return [
        f"{tag}:{hashlib.sha256(json.dumps(item, sort_keys=True).encode('utf-8')).hexdigest()}"
        for tag, items in tagged_sections
        for item in items
    ]


S2_S3_SECTION_SPECS: tuple[tuple[str, str, str, str, str], ...] = (
    ("taxonomy_versions", "taxv", "s2", "taxonomy_version", "taxonomy_version"),
    ("taxonomy_version_states", "taxs", "s2", "taxonomy_version_state", "record_id"),
    ("classification_assertions", "cls", "s2", "classification_assertion", "assertion_id"),
    ("entity_annotations", "eann", "s2", "entity_annotation", "annotation_id"),
    ("entity_hierarchy_edges", "ehedge", "s3", "entity_hierarchy_edge", "edge_id"),
    ("analytical_group_constraints", "agcon", "s3", "analytical_group_constraint", "constraint_id"),
    ("framework_parents", "fwpar", "s3", "framework_parent", "record_id"),
)
S2_S3_KEYS = tuple(spec[0] for spec in S2_S3_SECTION_SPECS)
_S2_S3_BY_KEY = {spec[0]: spec for spec in S2_S3_SECTION_SPECS}


def validate_s2_s3_item(key: str, item: dict) -> tuple[str, dict]:
    """Validate an S2/S3 section entry by plural section key and return `(id_value, payload)`."""
    _, _, stage, kind, id_field = _S2_S3_BY_KEY[key]
    if stage == "s2":
        from .requests import validate_s2_section_item
        payload = validate_s2_section_item(kind, item)
    else:
        payload = validate_s3_section_item(kind, item)
    return payload[id_field], payload


def assemble_extra_sections(
    documents: list[dict], decision_evidence: list[dict],
    calendar_regimes: list[dict], financial_periods: list[dict], legacy_period_attachments: list[dict],
    s2_s3: dict[str, list[dict]], candidates: list[dict], candidate_states: list[dict],
    observations: list[dict], added_evidence: list[dict], validity: list[dict],
    public_keys: list[dict], events: list[dict],
    *, has_s1_obs: bool, allow_registry_only: bool,
) -> tuple[int, dict]:
    """Validate emptiness, pick contract version (2 or 3), and drop empty request sections."""
    has_s1 = bool(calendar_regimes or financial_periods or legacy_period_attachments)
    has_s2_s3 = any(s2_s3.values())
    has_reg_only = allow_registry_only and bool(documents or candidates or candidate_states or decision_evidence or has_s2_s3)
    if not events and not added_evidence and not has_s1 and not has_s2_s3 and not has_reg_only:
        raise ValueError("the request publishes nothing and adds no evidence")
    version = 3 if (has_s1 or has_s1_obs or has_s2_s3) else 2
    sections = {k: v for k, v in (
        ("source_documents", documents), ("decision_evidence", decision_evidence),
        ("calendar_regimes", calendar_regimes), ("financial_periods", financial_periods),
        ("legacy_period_attachments", legacy_period_attachments), *s2_s3.items(),
        ("candidates", candidates), ("candidate_states", candidate_states),
        ("observations", observations), ("evidence", added_evidence), ("validity", validity),
        ("public_keys", public_keys), ("events", events),
    ) if v}
    return version, sections
