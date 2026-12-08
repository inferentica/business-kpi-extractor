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
from dataclasses import dataclass, field
from typing import Protocol

from .proposals import Proposal, ProposalError, parse_proposal, proposal_context
from .resolver import DECIDED, ESTABLISHED, Question, Resolution, resolve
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


def decide(question: Question, proposer: IdentityProposer | None = None, verifier: SemanticVerifier | None = None,
           cutoff: str | None = None, proposal_id: str | None = None, *, strict: bool = False) -> Assisted:
    deterministic = resolve(question, strict=strict)
    if deterministic.outcome in (DECIDED, ESTABLISHED) or proposer is None:
        return Assisted(deterministic, "deterministic")
    context = proposal_context(question)
    if not context:
        return Assisted(deterministic, "deterministic", problems=["no passage names either line"])
    raw = proposer.propose(question, context)
    try:
        data = json.loads(raw) if isinstance(raw, str) else dict(raw)
        if proposal_id:                 # identity and provenance are the caller's, never the model's
            data.update({"proposal_id": proposal_id, "provenance": "recorded"})
        proposal = parse_proposal(data)
    except (ValueError, TypeError, ProposalError) as error:
        return Assisted(deterministic, "deterministic_after_model", problems=[f"proposal refused: {error}"])
    resolution, report = validate_v2(proposal, question, verifier, cutoff, strict=strict)
    if resolution.outcome == DECIDED:
        return Assisted(resolution, "model_assisted", proposal, report)
    return Assisted(deterministic, "deterministic_after_model", proposal, report, report.refused())
