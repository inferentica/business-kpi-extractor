"""Validation v2 in the identity model evaluation (closure review 2026-12-05): the independent verifier through the
isolated adapter's shared budget (its own smaller reservation), and the offline replay of a recorded run's stored
proposals (no proposer or verifier call)."""
from __future__ import annotations

import dataclasses
import json
from typing import TYPE_CHECKING

from ..ai.calls import _strip_fences
from ..identity.proposals import Proposal, ProposedQuote
from ..identity.validation import VerifierAnswer, VerifierRequest
from .identity_resolve import question_of

if TYPE_CHECKING:
    from .identity_model_eval import Client

VERIFIER_SYSTEM = """You check one requirement against the passages given, and nothing else. You are not told what anyone
concluded. Answer with one JSON object and nothing else:
{"holds": "yes" | "no" | "not_stated", "passage_id": "<the id of the one passage that establishes it, or empty>",
 "span": "<the exact words of that passage that establish it, copied, or empty>"}
Say "yes" only when the passage itself states what the requirement asks about the named line; "no" when a passage states
the opposite; "not_stated" otherwise. Names, numbers, matching figures and general wording establish nothing."""


def verifier_prompt(request: VerifierRequest) -> str:
    lines = [f"Requirement: {request.question}", f"Old line names: {' / '.join(request.old_names) or '(none)'}",
             f"New line names: {' / '.join(request.new_names) or '(none)'}", "Passages:"]
    lines += [json.dumps({"id": p.id, "document": p.document, "text": p.text}, ensure_ascii=False) for p in request.passages]
    return "\n".join(lines)


class ModelVerifier:
    """The bounded independent verifier (validation layer B) through the same isolated adapter and budget: one call per
    requirement the deterministic recognizer left open, on authenticated passages bound to the subject only."""

    def __init__(self, client: Client, case_id: str):
        self.client, self.case_id, self.records = client, case_id, []

    def verify(self, request: VerifierRequest) -> VerifierAnswer:
        content, record = self.client.ask(f"{self.case_id}:verify:{request.requirement}", VERIFIER_SYSTEM,
                                          verifier_prompt(request), self.client.limits.verifier_output_tokens)
        self.records.append(record)
        try:
            data = json.loads(_strip_fences(content or ""))
            return VerifierAnswer(str(data.get("holds") or "not_stated"), str(data.get("passage_id") or ""),
                                  str(data.get("span") or ""))
        except (ValueError, AttributeError):
            return VerifierAnswer("not_stated")


def replay(recorded: dict, inputs: dict, sources: dict, validator: str = "v2") -> dict:
    """Re-validate a recorded run's parsed proposals with no proposer call (deterministic layers only: no verifier)."""
    from .identity_model_eval import CaseResult, apply_validator, finish
    cases = {c["id"]: c for c in inputs["cases"]}
    out = []
    for row in recorded["cases"]:
        result = CaseResult(**{k: v for k, v in row.items() if k in {f.name for f in dataclasses.fields(CaseResult)}})
        if row.get("proposal"):
            data = dict(row["proposal"])
            data["quotations"] = tuple(ProposedQuote(**q) for q in data.get("quotations") or [])
            for name in ("documents", "conflicting_evidence", "missing_evidence", "open_questions"):
                data[name] = tuple(data.get(name) or ())
            apply_validator(result, Proposal(**data), question_of(cases[row["id"]], sources), validator)
            finish(result, recorded["summary"].get("mode", "B"))
        out.append(dataclasses.asdict(result))
    return {**recorded, "replayed_with": validator, "cases": out,
            "predictions": {r["id"]: r["final"] for r in out}}
