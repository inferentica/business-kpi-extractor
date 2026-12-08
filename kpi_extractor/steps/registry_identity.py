"""Shared identity-decision bridge for `RegistryFlow` (P4-07).

Wires the single shared decision path into Core's gated runtime without creating a second resolver:
  Actual issuer disclosure
    -> Source & temporal context (strict)
    -> Deterministic identity resolution (`identity.assist.decide`)
    -> Optional bounded AI assistance (when authorized and not under NoAi)
    -> Semantic validation v2.2 (`identity.validation.validate_v2`)
    -> Registry consistency & analytical placement (`P4-06b`)
    -> Explicit publication authority (`CoreFeatureGates`)
    -> Actual request serializer (`identity.decisions.request_sections`)
    -> Local PostgreSQL publication boundary (`control.call('publish', ...)`)
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

from ..identity.assist import Assisted, IdentityProposer, decide
from ..identity.decisions import entity_review, request_sections
from ..identity.resolver import DECIDED, ESTABLISHED, UNRESOLVED, Question, Resolution
from ..identity.temporal import effective_cutoff_of
from ..identity.validation import SemanticVerifier
from ..registry import requests as build
from ..registry.view import RegistryView
from .feature_gates import CoreFeatureGates, FeatureGateError


@dataclass(frozen=True)
class IdentityDecisionInput:
    """Explicit strict runtime context for one identity question."""
    question: Question
    old_series: list[tuple[str, str]]
    new_series: list[tuple[str, str]]
    documents: list[dict]
    document_refs: dict[str, str]
    effective_from: dict | None = None
    cutoff: str | None = None
    known_from: str | None = None
    metric_key: str | None = None
    subject_refs: dict[str, dict] | None = None
    from_context: dict | None = None
    to_context: dict | None = None
    analytical_placement: dict | None = None


@dataclass
class IdentityDecisionOutcome:
    assisted: Assisted
    effective_cutoff: str | None
    authority_held: bool
    placement_held: bool
    request: dict
    review_candidates: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def _relationship_context(from_context: dict | None, to_context: dict | None) -> dict | None:
    out: dict = {}
    if from_context:
        out["from"] = dict(from_context)
    if to_context:
        out["to"] = dict(to_context)
    return out or None


def _placement_problem(placement: dict | None) -> str | None:
    if not placement:
        return None
    status = str(placement.get("status") or "").lower()
    if status == "unresolved":
        return str(placement.get("reason") or "analytical placement unresolved")
    framework_kind = str(placement.get("framework_kind") or "")
    if framework_kind == "native_framework" and not placement.get("analytical_group_id"):
        return "native_framework requires analytical_group_id before default adoption (no legacy fallback)"
    if placement.get("adopted_for_default") and not placement.get("analytical_group_id") and framework_kind != "legacy_unclassified":
        return "cannot adopt native framework as default without analytical_group_id"
    return None


def evaluate_identity_decision(
    item: IdentityDecisionInput,
    *,
    gates: CoreFeatureGates,
    company_id: str,
    view: RegistryView | None = None,
    proposer: IdentityProposer | None = None,
    verifier: SemanticVerifier | None = None,
    proposal_id: str | None = None,
    strict: bool = True,
) -> IdentityDecisionOutcome:
    """Run the shared identity decision sequence under strict context, shared cutoff, and explicit authority."""
    if gates.no_ai and (proposer is not None or verifier is not None):
        raise FeatureGateError("NoAi forbids model proposer or verifier invocation")
    if proposer is not None and not gates.identity_assist:
        raise FeatureGateError("model-assisted proposer requires KPI_IDENTITY_ASSIST=1")

    eff_cutoff_obj = effective_cutoff_of(item.question, item.cutoff)
    eff_cutoff = getattr(eff_cutoff_obj, "raw", eff_cutoff_obj)
    eff_cutoff_str = eff_cutoff if isinstance(eff_cutoff, str) else item.cutoff

    active_proposer = proposer if (gates.identity_assist and not gates.no_ai) else None
    active_verifier = verifier if (gates.identity_assist and not gates.no_ai) else None

    assisted = decide(
        item.question,
        proposer=active_proposer,
        verifier=active_verifier,
        cutoff=eff_cutoff_str,
        proposal_id=proposal_id,
        strict=strict,
    )
    resolution = assisted.resolution
    problems = list(assisted.problems)

    # Authority gate: Phase 4 Dev Shadow holds decided relationships as UNCERTAIN + candidate unless explicitly enabled.
    authority_held = False
    effective_resolution = resolution
    if resolution.outcome == DECIDED and not gates.deterministic_identity_publish:
        authority_held = True
        reason = "QUOTIVA_DETERMINISTIC_IDENTITY_PUBLISH is disabled: holding decided relationship as candidate"
        problems.append(reason)
        effective_resolution = replace(
            resolution,
            outcome=UNRESOLVED,
            type="UNCERTAIN",
            proposed=resolution.type,
            missing=list(resolution.missing) + [reason],
        )
    elif assisted.path == "model_assisted" and not gates.identity_assist:
        authority_held = True
        reason = "KPI_IDENTITY_ASSIST is disabled: holding model-assisted decision as candidate"
        problems.append(reason)
        effective_resolution = replace(
            resolution,
            outcome=UNRESOLVED,
            type="UNCERTAIN",
            proposed=resolution.type,
            missing=list(resolution.missing) + [reason],
        )

    # P4-06b analytical placement check: unresolved placement produces a candidate/hold, never legacy fallback adoption.
    placement_reason = _placement_problem(item.analytical_placement)
    placement_held = placement_reason is not None
    placement_payload = dict(item.analytical_placement) if item.analytical_placement else None
    if placement_held:
        problems.append(placement_reason)
        placement_payload = {
            **(placement_payload or {}),
            "status": "unresolved",
            "reason": placement_reason,
            "adopted_for_default": False,
        }

    rel_context = _relationship_context(item.from_context, item.to_context)
    request = request_sections(
        effective_resolution,
        company_id,
        item.old_series,
        item.new_series,
        item.documents,
        item.document_refs,
        effective_from=item.effective_from,
        metric_key=item.metric_key,
        known_from=item.known_from or eff_cutoff_str,
        subject_refs=item.subject_refs,
        context=rel_context,
        analytical_placement=placement_payload,
    )

    review_candidates: list[dict] = []
    if view is not None and request.get("relationships"):
        for rel in request["relationships"]:
            review_candidates.extend(entity_review(view, company_id, rel))
    if placement_held and item.new_series:
        sig = {
            "group_key": item.new_series[0][0],
            "kpi_key": item.new_series[0][1],
            "analytical_placement": placement_payload,
        }
        review_candidates.append(
            build.candidate(
                company_id,
                "analytical_placement",
                sig,
                summary={"reason": placement_reason, "legacy_fallback_blocked": True},
            )
        )
    if review_candidates and request:
        existing = list(request.get("candidates") or [])
        request["candidates"] = existing + review_candidates

    return IdentityDecisionOutcome(
        assisted=assisted,
        effective_cutoff=eff_cutoff_str,
        authority_held=authority_held,
        placement_held=placement_held,
        request=request,
        review_candidates=review_candidates,
        problems=problems,
    )


def discover_self_expanding(
    view: RegistryView,
    outcome,
    *,
    document,
    refreshed_series: set[tuple[str, str]],
) -> dict:
    """Self-expanding discovery report (P4-07 §18.4): runs even when 100% of existing mappings refresh cleanly.

    Distinguishes newly disclosed metrics/entities/measures, new reporting frameworks, and structural/basis changes
    without equating framework membership with new economic identity.
    """
    known_series = {(link["group_key"], link["kpi_key"]) for link in view.links}
    known_groups = {link["group_key"] for link in view.links}
    known_bases = {b.get("basis_ref") for b in view.bases if b.get("basis_ref")}
    new_metrics: list[dict] = []
    new_frameworks: list[dict] = []
    structural_changes: list[dict] = []

    for discovery in getattr(outcome, "discoveries", ()) or ():
        kind = getattr(discovery, "kind", "")
        group = getattr(discovery, "group_key", "") or ""
        label = getattr(discovery, "label", "") or ""
        detail = getattr(discovery, "detail", None) or {}
        structure = str(detail.get("structure") or "original")
        series = (group, detail.get("kpi_key") or getattr(discovery, "candidate_id", ""))
        if kind == "reporting_change":
            structural_changes.append({
                "filing": document.accession,
                "group_key": group,
                "label": label,
                "change": (getattr(discovery, "signature", None) or {}).get("change"),
                "structure": structure,
            })
            if structure not in ("original", "") and f"basis:{view.company_id}:{group}:{structure}" not in known_bases:
                new_frameworks.append({
                    "filing": document.accession,
                    "group_key": group,
                    "structure": structure,
                    "candidate_only": True,
                    "equates_to_new_economic_identity": False,
                })
            continue
        if group and group not in known_groups:
            new_frameworks.append({
                "filing": document.accession,
                "group_key": group,
                "structure": structure,
                "candidate_only": True,
                "equates_to_new_economic_identity": False,
            })
        if series not in known_series and series not in refreshed_series:
            new_metrics.append({
                "filing": document.accession,
                "candidate_id": getattr(discovery, "candidate_id", ""),
                "group_key": group,
                "label": label,
                "measure": getattr(discovery, "measure", None),
                "kind": kind,
                "state": "candidate",
            })

    return {
        "ran_despite_clean_refresh": bool(refreshed_series),
        "refreshed_series_count": len(refreshed_series),
        "new_metrics": new_metrics,
        "new_frameworks": new_frameworks,
        "structural_changes": structural_changes,
    }
