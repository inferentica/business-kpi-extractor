"""Validation v2 in the identity model evaluation (closure review 2026-12-05): the independent verifier through the
isolated adapter's shared budget (its own smaller reservation), and the offline replay of a recorded run's stored
proposals (no proposer or verifier call)."""
from __future__ import annotations

import dataclasses
import json
from typing import TYPE_CHECKING

from ..ai.calls import _strip_fences
from ..identity.assist import scoped_question
from ..identity.proposals import Proposal, ProposedQuote
from ..identity.resolver import DECIDED
from ..identity.validation import VALIDATOR_VERSION, VerifierAnswer, VerifierRequest, validate_v2
from .identity_resolve import question_of

if TYPE_CHECKING:
    from .identity_model_eval import Client

VERIFIER_SYSTEM = """You check one requirement against the passages given, and nothing else. You are not told what anyone
concluded. Answer with one valid RFC-8259 JSON object and nothing else:
{"holds": "yes" | "no" | "not_stated", "passage_id": "<the id of the one passage that establishes it, or empty>",
 "span": "<the exact words of that passage that establish it, copied, or empty>"}
Say "yes" only when the passage itself states what the requirement asks about the named line for the specified
subject_kind, measure, and target_period; "no" when a passage states the opposite; "not_stated" otherwise.
For old_definition or new_definition requirements, a passage describing what the named segment/business includes,
provides, or how the metric is defined, refined, or reported satisfies the requirement even without repeating
target_period or measure. For ended, a completed divestiture, sale, spin-off, separation, ceased operations, or
discontinued-operations classification establishes it (planned or announced deals do not). Names, numbers, matching
figures, prior-year comparative notes, and general wording establish nothing."""


def verifier_prompt(request: VerifierRequest) -> str:
    lines = [
        f"Requirement ({request.requirement}): {request.question}",
        f"Old line names: {' / '.join(request.old_names) or '(none)'}",
        f"New line names: {' / '.join(request.new_names) or '(none)'}",
        f"Subject kind: {request.subject_kind or 'unspecified'}",
        f"Measure: {request.measure_family or 'unspecified'}"
        + (f" ({request.canonical_metric})" if request.canonical_metric else ""),
        f"Target period: {request.target_period or 'unspecified'}",
    ]
    if request.observation_period:
        lines.append(f"Observation period: {request.observation_period}")
    if request.old_definition:
        lines.append(f"Old definition: {request.old_definition}")
    if request.new_definition:
        lines.append(f"New definition: {request.new_definition}")
    if request.old_basis or request.new_basis:
        lines.append(f"Reporting basis: old={request.old_basis or 'unspecified'}, new={request.new_basis or 'unspecified'}")
    if request.unit:
        lines.append(f"Unit: {request.unit}")
    lines.append("Passages:")
    for p in request.passages:
        row = {"id": p.id, "document": p.document, "text": p.text}
        if p.source_role:
            row["role"] = p.source_role
        if p.disclosed_at:
            row["disclosed_at"] = p.disclosed_at
        if p.reporting_period:
            row["reporting_period"] = p.reporting_period
        lines.append(json.dumps(row, ensure_ascii=False))
    return "\n".join(lines)


class ModelVerifier:
    """The bounded independent verifier (validation layer B) through the same isolated adapter and budget: one call per
    requirement the deterministic recognizer left open, on authenticated passages bound to the subject only."""

    def __init__(self, client: Client, case_id: str, anonymizer=None):
        self.client, self.case_id, self.anonymizer, self.records = client, case_id, anonymizer, []

    def verify(self, request: VerifierRequest) -> VerifierAnswer:
        req = self.anonymizer.anonymize_verifier_request(request) if self.anonymizer is not None else request
        prompt = verifier_prompt(req)
        if self.anonymizer is not None:
            from .anonymize import assert_no_filename_leaks
            assert_no_filename_leaks(prompt, self.anonymizer.real_documents)
        content, record = self.client.ask(f"{self.case_id}:verify:{req.requirement}", VERIFIER_SYSTEM,
                                          prompt, self.client.limits.verifier_output_tokens)
        self.records.append(record)
        try:
            data = json.loads(_strip_fences(content or ""))
            return VerifierAnswer(str(data.get("holds") or "not_stated"), str(data.get("passage_id") or ""),
                                  str(data.get("span") or ""),
                                  requirement=str(data.get("requirement") or request.requirement))
        except (ValueError, AttributeError):
            return VerifierAnswer("not_stated", requirement=request.requirement)


def replay(recorded: dict, inputs: dict, sources: dict, validator: str = "v2", strict: bool = True) -> dict:
    """Re-validate a recorded run's parsed proposals with no proposer call (deterministic layers only: no verifier)."""
    from .identity_model_eval import CaseResult
    cases = {c["id"]: c for c in inputs["cases"]}
    mode = recorded["summary"].get("mode", "B")
    out = []
    for row in recorded["cases"]:
        result = CaseResult(**{k: v for k, v in row.items() if k in {f.name for f in dataclasses.fields(CaseResult)}})
        result.registry_request = None
        result.verifier_calls = []
        result.report = None
        result.refused = []
        result.validator_outcome = None
        result.validator_type = None
        if row.get("proposal"):
            data = dict(row["proposal"])
            data["quotations"] = tuple(ProposedQuote(**q) for q in data.get("quotations") or [])
            for name in ("documents", "conflicting_evidence", "missing_evidence", "open_questions"):
                data[name] = tuple(data.get(name) or ())
            q_case = question_of(cases[row["id"]], sources)
            active_q = scoped_question(q_case, strict=strict and bool(q_case.cutoff) and bool(q_case.period)) if q_case.cutoff else q_case
            apply_validator(result, Proposal(**data), active_q, validator, strict=strict)
            finish(result, mode)
        else:
            result.final = "UNCERTAIN" if mode == "C" else result.deterministic
            result.final_by = "model_assisted" if mode == "C" else "deterministic"
        out.append(dataclasses.asdict(result))
    from .identity_boundary import reconcile_company_entity_kinds
    reconcile_company_entity_kinds(out, inputs)
    rows = [CaseResult(**{k: v for k, v in r.items() if k in {f.name for f in dataclasses.fields(CaseResult)}}) for r in out]
    # Recomputed from the replayed rows (never the recorded run's summary); the recorded one is kept apart.
    return {**{k: v for k, v in recorded.items() if k not in ("summary", "report")}, "replayed_with": validator,
            "replayed_strict_context": strict,
            "recorded_summary": recorded.get("summary"), "summary": {**summarize(rows, mode), "replay": True},
            "cases": out, "predictions": {r["id"]: r["final"] for r in out}}


def apply_validator(result, proposal, question, validator: str, verifier=None, strict: bool = True) -> None:
    """The chosen validator's verdict on one parsed proposal (live, or replayed from a recorded run)."""
    result.validator = validator
    if validator == "v2":
        validated, report = validate_v2(proposal, question, verifier, strict=strict)
        refused = report.refused()
        result.report = {**dataclasses.asdict(report), "version": VALIDATOR_VERSION}
        result.verifier_calls = [{k: r.get(k) for k in ("status", "prompt_tokens", "completion_tokens", "cost_cny")}
                                 for r in (verifier.records if verifier is not None else [])]
    else:
        from ..identity.proposals import validate
        validated, refused = validate(proposal, question)
    result.validator_outcome, result.validator_type, result.refused = validated.outcome, validated.type, refused
    # The request the registry would receive for a model-accepted decision (checked at the publication boundary).
    if validator == "v2" and validated.outcome == DECIDED:
        from .identity_boundary import registry_request
        cik = str(question.company_id).removeprefix("cik:") or "0"
        result.registry_request = registry_request(result.id, validated, question, cik)


def finish(result, mode: str):
    result.final, result.final_by = result.deterministic, "deterministic"
    if mode == "C":
        if result.validator_outcome == DECIDED:
            result.final, result.final_by = result.validator_type, "model_assisted"
        else:
            result.final, result.final_by = "UNCERTAIN", "model_assisted"
    elif mode == "B" and result.deterministic == "UNCERTAIN" and result.validator_outcome == DECIDED:
        result.final, result.final_by = result.validator_type, "model_assisted"
    return result


def summarize(results: list, mode: str, client=None, stopped: str | None = None, seconds: float = 0.0) -> dict:
    """A run's decision summary, computed from its case rows (a replay recomputes it; nothing is carried over)."""
    return {"mode": mode, "cases": len(results), "deterministic_decisions": sum(r.deterministic != "UNCERTAIN" for r in results),
            "model_calls": client.calls if client else 0, "retries": client.retries if client else 0,
            "verifier_calls": sum(len(r.verifier_calls or []) for r in results),
            "prompts_built": sum(bool(r.prompt_tokens) for r in results),
            "estimated_prompt_tokens": sum(r.prompt_tokens for r in results),
            "proposals_parsed": sum(r.proposed is not None for r in results),
            "validator_accepted": sum(r.validator_outcome == DECIDED for r in results),
            "registry_requests": sum(bool(r.registry_request) for r in results),
            "model_decisions": sum(r.final_by == "model_assisted" and r.final != "UNCERTAIN" for r in results),
            "final_decisions": sum(r.final != "UNCERTAIN" for r in results),
            "spent_cny": round(client.spent, 6) if client else 0.0,
            "failed_requests_charged_at_reservation": client.charged_failures if client else 0,
            "tokens": dict(client.tokens) if client else {}, "budget_stop": stopped, "runtime_seconds": round(seconds, 2)}


class Ledger:
    """The experiment's cumulative budget across every invocation (owner 2026-12-06: the call and CNY ceilings apply to all
    phases together). A JSON file of settled calls and CNY per run; a client checks its limits against the ledger plus its
    own, and the run's totals are added when it ends (or after each call, so an interrupted run is still counted)."""

    def __init__(self, path):
        from pathlib import Path
        self.path = Path(path)
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {"runs": {}}

    @property
    def calls(self) -> int:
        return sum(r["calls"] for r in self.data["runs"].values())

    @property
    def spent(self) -> float:
        return sum(r["spent_cny"] for r in self.data["runs"].values())

    def settle(self, run_id: str, calls: int, spent: float, tokens: dict) -> None:
        """This run's settled totals (replacing its earlier entry: a run is counted once, at its latest totals)."""
        self.data["runs"][run_id] = {"calls": calls, "spent_cny": round(spent, 6), "tokens": dict(tokens)}
        self.path.write_text(json.dumps(self.data, indent=1))
