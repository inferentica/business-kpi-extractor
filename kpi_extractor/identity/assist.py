"""The one entry point for identity decisions, deterministic or model-assisted (Phase 3 closure boundary, 2026-12-05).

    decide(question, proposer=None, verifier=None, cutoff=None) -> Assisted

1. The deterministic resolver decides first. Its decision (or an established identity) stands; no model is asked.
2. Only when it leaves the question unresolved, and only when a proposer is given, the proposer's answer is parsed
   (`identity.proposals.parse_proposal`) and validated in three layers (`identity.validation.validate_v2`): authenticity,
   sufficiency (deterministic, or the independent verifier when one is given), registry consistency.
3. The result is a `Resolution` either way: `identity.decisions.request_sections` turns it into registry sections, with
   `decided_by: model:<proposal_id>` and `method: model_assisted` for a validated proposal, under the extractor's
   authority (the backend refuses an owner's decider from the extractor and requires the quotations each type needs).
   A proposal that is not validated never decides: the deterministic outcome stands, and the proposal is kept as review
   context on the candidate (`Assisted.proposal`).

Nothing here calls a model or reads a credential. The registry flow does not call `decide` with a proposer today: model
assistance is off (`identity_assist_enabled`, default off; no production use is authorized). Phase 4 passes a proposer
and a verifier built on the isolated adapter (`evals.identity_model_eval.Client`) or a production one, through this same
function; no second pipeline and no registry change is needed."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, replace
from typing import Protocol

from .continuity import resolve_issuer_metric_context
from .contracts import TimestampValue
from .proposals import Proposal, ProposalError, parse_proposal, proposal_context
from .resolver import DECIDED, ESTABLISHED, UNRESOLVED, Question, Resolution, resolve
from .temporal import effective_cutoff_of, eligible_sources, strict_context_problems
from .validation import Report, SemanticVerifier, validate_v2

ENV = "KPI_IDENTITY_ASSIST"


def identity_assist_enabled(env=None) -> bool:
    """Model assistance is off unless explicitly enabled (Phase 4, with its own authorization)."""
    return (env if env is not None else os.environ).get(ENV, "") == "1"


class IdentityProposer(Protocol):
    def propose(self, question: Question, context: list[dict]) -> str | dict: ...


@dataclass
class Assisted:
    resolution: Resolution
    path: str                                   # deterministic | model_assisted | deterministic_after_model
    proposal: Proposal | None = None
    report: Report | None = None
    problems: list[str] = field(default_factory=list)


def scoped_question(question: Question, cutoff: str | None = None, *, strict: bool = False) -> Question:
    """Return a non-mutating Question copy scoped to ONE authoritative effective cutoff and its eligible sources
    (B2-C1, B2-F2). In strict mode, overlap entries require BOTH referenced sources to be present and eligible in
    `allowed` (never treating missing sources as eligible), and an un-scoped registry view is dropped whenever a
    stricter cutoff is supplied so future registry state cannot leak into proposer-facing context."""
    eff_cutoff = effective_cutoff_of(question, cutoff)
    allowed = eligible_sources(question, eff_cutoff, strict=strict)
    eff_raw = getattr(eff_cutoff, "raw", eff_cutoff)
    temporal = question.temporal
    if temporal is not None and eff_cutoff is not None:
        try:
            parsed_cutoff = TimestampValue.parse(eff_cutoff)
        except ValueError:
            parsed_cutoff = None
        if parsed_cutoff is not None:
            temporal = replace(temporal, cutoff=parsed_cutoff)
    if strict:
        overlaps = [o for o in question.overlaps if o.old_source in allowed and o.new_source in allowed]
    else:
        overlaps = [
            o for o in question.overlaps
            if (o.old_source not in question.sources or o.old_source in allowed)
            and (o.new_source not in question.sources or o.new_source in allowed)
        ]
    registry = question.registry
    if strict and registry is not None and cutoff is not None:
        reg_cutoff = getattr(registry, "cutoff", None)
        if reg_cutoff is None or reg_cutoff != eff_raw:
            registry = None
    scoped = replace(
        question,
        sources=allowed,
        new_sources=tuple(k for k in question.new_sources if k in allowed),
        old_sources=tuple(k for k in question.old_sources if k in allowed),
        overlaps=overlaps,
        cutoff=eff_raw if isinstance(eff_raw, str) else question.cutoff,
        temporal=temporal,
        registry=registry,
    )
    if scoped.measure == "other_kpi" and not (scoped.canonical_metric or (scoped.subject_context and scoped.subject_context.canonical_metric)):
        res_measure, res_canonical = resolve_issuer_metric_context(scoped, cutoff=eff_cutoff, strict=strict)
        if res_measure != scoped.measure or res_canonical != scoped.canonical_metric:
            sc = replace(scoped.subject_context, measure_family=res_measure, canonical_metric=res_canonical) if scoped.subject_context else None
            scoped = replace(scoped, measure=res_measure, canonical_metric=res_canonical, subject_context=sc)
    return scoped


def decide(question: Question, proposer: IdentityProposer | None = None, verifier: SemanticVerifier | None = None,
           cutoff: str | None = None, proposal_id: str | None = None, *, strict: bool = False) -> Assisted:
    if strict and (problems := strict_context_problems(question, cutoff)):
        blocked = Resolution(UNRESOLVED, rationale="strict temporal context required", missing=problems,
                             validation_mode="strict")
        return Assisted(blocked, "deterministic", problems=problems)
    eff_cutoff = effective_cutoff_of(question, cutoff)
    scoped = scoped_question(question, cutoff, strict=strict)
    deterministic = resolve(scoped, strict=strict)
    if deterministic.outcome in (DECIDED, ESTABLISHED) or proposer is None:
        return Assisted(deterministic, "deterministic")
    context = proposal_context(scoped)
    if not context:
        return Assisted(deterministic, "deterministic", problems=["no passage names either line"])
    raw = proposer.propose(scoped, context)
    try:
        data = json.loads(raw) if isinstance(raw, str) else dict(raw)
        if proposal_id:                 # identity and provenance are the caller's, never the model's
            data.update({"proposal_id": proposal_id, "provenance": "recorded"})
        proposal = parse_proposal(data)
    except (ValueError, TypeError, ProposalError) as error:
        return Assisted(deterministic, "deterministic_after_model", problems=[f"proposal refused: {error}"])
    resolution, report = validate_v2(proposal, scoped, verifier, getattr(eff_cutoff, "raw", eff_cutoff), strict=strict)
    if resolution.outcome == DECIDED:
        return Assisted(resolution, "model_assisted", proposal, report)
    return Assisted(deterministic, "deterministic_after_model", proposal, report, report.refused())
