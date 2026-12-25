"""Shared identity-decision bridge for `RegistryFlow` (P4-07, B3-C1, B3-C2).

Wires the single shared decision path into Core's actual runtime without creating a second resolver:
  Actual issuer disclosure
    -> Financial discovery
    -> Strict identity question construction (`build_runtime_identity_inputs`)
    -> Deterministic identity resolution (`identity.assist.decide`)
    -> Optional bounded AI assistance (when authorized, injected, and not under NoAi)
    -> Semantic validation v2.2 (`identity.validation.validate_v2`)
    -> Registry consistency & analytical placement (`P4-06b`)
    -> Explicit publication authority (`CoreFeatureGates`)
    -> Actual request serializer (`identity.decisions.request_sections`)
    -> Atomic merge into establishment publication request (`merge_identity_sections`)
    -> PostgreSQL publication boundary (`control.call('publish', ...)`)
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

from ..identity.assist import Assisted, IdentityProposer, decide
from ..identity.contracts import SubjectContext, TemporalContext, TimestampValue, fiscal_window_for
from ..identity.decisions import entity_review, request_sections
from ..identity.passages import SourceText, extract_filing_calendar, infer_source_roles
from ..identity.resolver import DECIDED, ESTABLISHED, UNRESOLVED, Line, Question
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
    if placement.get("basis_compatibility") == "UNRESOLVED":
        return "basis compatibility is UNRESOLVED: cannot adopt native framework"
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

    # B3-C2 §5.1: clearly report when KPI_IDENTITY_ASSIST is enabled but required adapters are unavailable.
    if (
        gates.identity_assist
        and not gates.no_ai
        and resolution.outcome not in (DECIDED, ESTABLISHED)
        and (active_proposer is None or active_verifier is None)
    ):
        problems.append("assistant_unavailable: model proposer or verifier adapter not injected")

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

    # P4-06b analytical placement check: unresolved placement produces a durable candidate/hold, never legacy fallback.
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
                "reporting_change",
                sig,
                summary={"category": "analytical_placement", "reason": placement_reason, "legacy_fallback_blocked": True},
            )
        )
    # B3-C2 §5.4: even when outcome == ESTABLISHED (request_sections() == {}), durably persist review_candidates
    # without publishing any unauthorized financial observation.
    if review_candidates:
        if not request:
            request = {"candidates": list(review_candidates)}
            if item.documents:
                request["source_documents"] = list(item.documents)
        else:
            request["candidates"] = list(request.get("candidates") or []) + review_candidates

    return IdentityDecisionOutcome(
        assisted=assisted,
        effective_cutoff=eff_cutoff_str,
        authority_held=authority_held,
        placement_held=placement_held,
        request=request,
        review_candidates=review_candidates,
        problems=problems,
    )


def _source_text_from_doc(doc, key: str, role: str, reporting_period: dict | None, fye: str | None) -> SourceText | None:
    raw = getattr(doc, "raw", None)
    if not raw:
        return None
    raw_bytes = raw if isinstance(raw, bytes) else str(raw).encode("utf-8")
    form = getattr(doc, "form", "")
    ext_fye, ext_rp = extract_filing_calendar(raw_bytes, form=form) if (fye is None or reporting_period is None) else (None, None)
    reg = getattr(doc, "registration", None)
    url = getattr(reg, "source_url", None) or f"https://sec.local/{getattr(doc, 'accession', key)}"
    return SourceText(
        key,
        raw_bytes,
        url,
        disclosed_at=getattr(doc, "accepted", None),
        meta={"company_id": getattr(doc, "company_id", ""), "role": role, "form": form},
        reporting_period=reporting_period or ext_rp,
        fiscal_year_end=fye or ext_fye,
    )


def build_runtime_identity_inputs(
    company_id: str,
    view: RegistryView,
    candidate_relationships: list[dict],
    document,
    history: list,
    companions: list,
    *,
    effective_from: dict | None,
    fiscal_year_end: str | None,
    basis_of=None,
) -> list[IdentityDecisionInput]:
    """Construct strict `IdentityDecisionInput`s from actual issuer disclosures and registry state (B3-C1 §4.3).

    Never fabricates missing fiscal/temporal metadata: when required context is missing, leaves `TemporalContext`
    incomplete so strict `decide()` fails closed to an explicit unresolved candidate/hold.
    """
    if not candidate_relationships:
        return []
    cutoff = getattr(document, "accepted", None)
    docs_reg: list[dict] = []
    doc_refs: dict[str, str] = {}
    sources: dict[str, SourceText] = {}
    new_keys: list[str] = []
    old_keys: list[str] = []

    def _add(doc, key: str, role: str, rep_period: dict | None):
        reg = getattr(doc, "registration", None)
        if reg is not None:
            payload = reg.payload()
            if payload["document_ref"] not in {d["document_ref"] for d in docs_reg}:
                docs_reg.append(payload)
            doc_refs[key] = payload["document_ref"]
        src = _source_text_from_doc(doc, key, role, rep_period, fiscal_year_end)
        if src is not None:
            sources[key] = src
            (new_keys if role == "new" else old_keys).append(key)

    _add(document, f"new:{document.accession}", "new", effective_from)
    for idx, comp in enumerate(companions or ()):
        _add(comp, f"comp:{idx}:{comp.accession}", "new", effective_from)
    for idx, prev in enumerate(history or ()):
        _add(prev, f"old:{idx}:{prev.accession}", "old", None)
    if (not old_keys or not new_keys) and len(sources) >= 2 and effective_from:
        inf_old, inf_new, inferred = infer_source_roles(tuple(sources), sources, effective_from, cutoff=cutoff)
        if inferred:
            old_keys, new_keys = list(inf_old), list(inf_new)
    if not fiscal_year_end:
        fiscal_year_end = next((s.fiscal_year_end for s in sources.values() if s.fiscal_year_end), None)

    temporal: TemporalContext | None = None
    if effective_from and fiscal_year_end and cutoff:
        win = fiscal_window_for(effective_from, fiscal_year_end)
        ts = TimestampValue.parse(cutoff)
        if win is not None and ts is not None:
            temporal = TemporalContext(target_period=win, observation_period=win, cutoff=ts)

    out: list[IdentityDecisionInput] = []
    for rel in candidate_relationships:
        old_series = [(s["group_key"], s["kpi_key"]) for s in rel.get("from_series") or []]
        new_series = [(s["group_key"], s["kpi_key"]) for s in rel.get("to_series") or []]
        if not new_series and not old_series:
            continue
        old_label = (rel.get("decision") or {}).get("old_label") or (old_series[0][1] if old_series else "")
        new_label = (rel.get("decision") or {}).get("new_label") or (new_series[0][1] if new_series else "")
        decision = rel.get("decision") or {}
        measure = decision.get("measure")
        subject_kind = decision.get("subject_kind")
        sc = SubjectContext(subject_kind=subject_kind, measure_family=measure, canonical_metric=decision.get("canonical_metric") or measure)
        q = Question(
            company_id=company_id,
            old=Line.of(old_label or "unknown_old"),
            new=Line.of(new_label or "unknown_new"),
            sources=sources,
            new_sources=tuple(new_keys),
            old_sources=tuple(old_keys),
            registry=view,
            old_series=old_series[0] if len(old_series) == 1 else None,
            new_series=new_series[0] if len(new_series) == 1 else None,
            period=effective_from,
            measure=measure,
            canonical_metric=sc.canonical_metric,
            subject_kind=subject_kind,
            cutoff=cutoff,
            temporal=temporal,
            subject_context=sc,
            fiscal_year_end=fiscal_year_end,
        )
        to_basis = basis_of(new_series[0][0], "original") if (basis_of and new_series) else None
        to_ctx = (
            {"definition_ref": f"def:{company_id}:{new_series[0][0]}:{new_series[0][1]}:1", "basis_ref": to_basis}
            if new_series and to_basis
            else None
        )
        out.append(
            IdentityDecisionInput(
                question=q,
                old_series=old_series,
                new_series=new_series,
                documents=list(docs_reg),
                document_refs=dict(doc_refs),
                effective_from=effective_from,
                cutoff=cutoff,
                known_from=cutoff,
                to_context=to_ctx,
                analytical_placement=(rel.get("decision") or {}).get("analytical_placement"),
            )
        )
    return out


def merge_identity_sections(base_request: dict, identity_request: dict, *, prefix: str = "id") -> dict:
    """Atomically merge validated identity request sections into an establishment request (B3-C1 §4.4).

    Re-prefixes `&q*` decision-evidence tokens so tokens never collide across decisions or with base quotes.
    """
    if not identity_request:
        return base_request
    out = dict(base_request)
    token_map: dict[str, str] = {}
    new_ev: list[dict] = []
    for idx, ev in enumerate(identity_request.get("decision_evidence") or (), start=1):
        ev_copy = dict(ev)
        old_tok = ev_copy.get("ref")
        if old_tok:
            new_tok = f"{prefix}_{idx}_{old_tok}"
            token_map[f"&{old_tok}"] = f"&{new_tok}"
            ev_copy["ref"] = new_tok
        new_ev.append(ev_copy)

    def _remap(ids: list[str] | None) -> list[str]:
        return [token_map.get(tok, tok) for tok in (ids or ())]

    known_docs = {d["document_ref"] for d in out.get("source_documents") or ()}
    merged_docs = list(out.get("source_documents") or ()) + [
        d for d in (identity_request.get("source_documents") or ()) if d["document_ref"] not in known_docs
    ]
    if merged_docs:
        out["source_documents"] = merged_docs
    if new_ev:
        out["decision_evidence"] = list(out.get("decision_evidence") or ()) + new_ev
    for rel in identity_request.get("relationships") or ():
        r_copy = dict(rel)
        if "evidence_ids" in r_copy:
            r_copy["evidence_ids"] = _remap(r_copy["evidence_ids"])
        out["relationships"] = list(out.get("relationships") or ()) + [r_copy]
    for sec in ("candidates", "series_links"):
        if identity_request.get(sec):
            out[sec] = list(out.get(sec) or ()) + list(identity_request[sec])
    return out


def discover_self_expanding(
    view: RegistryView,
    outcome,
    *,
    document,
    refreshed_series: set[tuple[str, str]],
) -> dict:
    """Self-expanding discovery report (P4-07 §18.4): runs even when 100% of existing mappings refresh cleanly."""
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
                "filing": document.accession, "group_key": group, "label": label,
                "change": (getattr(discovery, "signature", None) or {}).get("change"), "structure": structure,
            })
            if structure not in ("original", "") and f"basis:{view.company_id}:{group}:{structure}" not in known_bases:
                new_frameworks.append({
                    "filing": document.accession, "group_key": group, "structure": structure,
                    "candidate_only": True, "equates_to_new_economic_identity": False,
                })
            continue
        if group and group not in known_groups:
            new_frameworks.append({
                "filing": document.accession, "group_key": group, "structure": structure,
                "candidate_only": True, "equates_to_new_economic_identity": False,
            })
        if series not in known_series and series not in refreshed_series:
            new_metrics.append({
                "filing": document.accession, "candidate_id": getattr(discovery, "candidate_id", ""),
                "group_key": group, "label": label, "measure": getattr(discovery, "measure", None),
                "kind": kind, "state": "candidate",
            })

    return {
        "ran_despite_clean_refresh": bool(refreshed_series),
        "refreshed_series_count": len(refreshed_series),
        "new_metrics": new_metrics,
        "new_frameworks": new_frameworks,
        "structural_changes": structural_changes,
    }


_DISCOVERY_KIND_MAP = {
    "xbrl_member": "new_member",
    "table_row": "new_table_metric",
    "sentence_metric": "new_text_metric",
}


def durable_discovery_candidates(company_id: str, self_expanding: dict, *, document_ref: str | None = None) -> list[dict]:
    """Turn self-expanding discoveries into durable `candidates` records matching `registry.candidates.kind`
    (never auto-adopting native frameworks)."""
    out: list[dict] = []
    for m in self_expanding.get("new_metrics") or ():
        cand_kind = _DISCOVERY_KIND_MAP.get(str(m.get("kind") or ""), "new_member")
        out.append(
            build.candidate(
                company_id,
                cand_kind,
                {"group_key": m["group_key"], "label": m["label"], "candidate_id": m["candidate_id"], "kind": m["kind"]},
                document_ref=document_ref,
                summary={"category": "discovery", "state": "candidate", "measure": m.get("measure"), "filing": m.get("filing")},
            )
        )
    for fw in self_expanding.get("new_frameworks") or ():
        out.append(
            build.candidate(
                company_id,
                "new_group",
                {"group_key": fw["group_key"], "structure": fw["structure"]},
                document_ref=document_ref,
                summary={"category": "framework_discovery", "candidate_only": True,
                         "equates_to_new_economic_identity": False, "filing": fw.get("filing")},
            )
        )
    return out
