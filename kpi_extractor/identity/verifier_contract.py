"""Semantic validation v2.2 requirement-authority matrix, verifier contract, and cardinality guards (`P4-04`).

Keeps `validation.py` focused on the three-layer orchestration while centralizing:
- The 4-tier requirement-authority matrix (`AUTHORITY_TIERS`).
- Period-, measure-, and subject-aware `VerifierRequest` / `VerifierPassage` / `VerifierAnswer` contracts with
  opaque document keys (`doc_1`, `doc_2`, ...) to avoid filename metadata leakage (OD-4).
- Strict verifier-response validation (wrong requirement, nonexistent span, verifier failure -> refused;
  `holds == "no"` -> escalates to `CONFLICTING`).
- Deterministic structural cardinality and `subject_kind` compatibility guards.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from .passages import Passage
    from .proposals import Proposal
    from .resolver import Question

# 4-tier requirement-authority matrix (Phase 4 System Design §3.3)
DETERMINISTIC_ONLY = "deterministic_only"
BOUNDED_VERIFIER = "bounded_verifier"
STRONGER_EVIDENCE_REQUIRED = "stronger_evidence_required"
OWNER_ONLY = "owner_only"

AUTHORITY_TIERS: dict[str, str] = {
    "authenticity": DETERMINISTIC_ONLY,
    "temporal_binding": DETERMINISTIC_ONLY,
    "measure_filter": DETERMINISTIC_ONLY,
    "unchanged": DETERMINISTIC_ONLY,
    "cardinality": DETERMINISTIC_ONLY,
    "subject_kind": DETERMINISTIC_ONLY,
    "contradiction": DETERMINISTIC_ONLY,
    "registry_consistency": DETERMINISTIC_ONLY,
    "scope_change": BOUNDED_VERIFIER,
    "membership_change": BOUNDED_VERIFIER,
    "basis_change": BOUNDED_VERIFIER,
    "split": BOUNDED_VERIFIER,
    "merger": BOUNDED_VERIFIER,
    "begun": BOUNDED_VERIFIER,
    "ended": BOUNDED_VERIFIER,
    "rename": BOUNDED_VERIFIER,
    "old_definition": BOUNDED_VERIFIER,
    "new_definition": BOUNDED_VERIFIER,
    "silent_disclosure": STRONGER_EVIDENCE_REQUIRED,
    "undated_transition": STRONGER_EVIDENCE_REQUIRED,
    "unresolved_contradiction": OWNER_ONLY,
    "cross_measure_override": OWNER_ONLY,
}

_VALID_HOLDS = frozenset({"yes", "no", "not_stated"})


@dataclass(frozen=True)
class VerifierPassage:
    """One authenticated, subject-bound passage presented to the independent verifier with opaque document key."""
    id: str
    document: str
    text: str
    source_role: str | None = None
    disclosed_at: str | None = None
    reporting_period: str | None = None


@dataclass(frozen=True)
class VerifierRequest:
    """One requirement, subject/measure/period context, and authenticated passages: never the proposer's conclusion."""
    requirement: str
    question: str
    old_names: tuple[str, ...]
    new_names: tuple[str, ...]
    passages: tuple[VerifierPassage, ...]
    subject_kind: str | None = None
    measure_family: str | None = None
    canonical_metric: str | None = None
    target_period: str | None = None
    observation_period: str | None = None
    purpose: str | None = None
    authority_tier: str = BOUNDED_VERIFIER


@dataclass(frozen=True)
class VerifierAnswer:
    holds: str                 # "yes" | "no" | "not_stated"
    passage_id: str = ""
    span: str = ""             # verbatim words of that passage that establish it
    requirement: str = ""      # optional echo of request.requirement; mismatched value is refused


class SemanticVerifier(Protocol):
    def verify(self, request: VerifierRequest) -> VerifierAnswer: ...


def opaque_document_map(doc_keys: list[str]) -> dict[str, str]:
    """Map source document keys deterministically to opaque `doc_1`, `doc_2`, ... labels (OD-4)."""
    mapping: dict[str, str] = {}
    for key in doc_keys:
        if key not in mapping:
            mapping[key] = f"doc_{len(mapping) + 1}"
    return mapping


def format_period_label(window_or_dict: object) -> str | None:
    if window_or_dict is None:
        return None
    fy = getattr(window_or_dict, "fiscal_year", None)
    fp = getattr(window_or_dict, "fiscal_period", None)
    if fy is not None and fp is not None:
        return f"FY{fy}-{fp}"
    if isinstance(window_or_dict, dict) and window_or_dict.get("fiscal_year"):
        return f"FY{window_or_dict['fiscal_year']}-{window_or_dict.get('fiscal_period', 'FY')}"
    return None


def validate_verifier_answer(answer: VerifierAnswer, request: VerifierRequest,
                             candidates: dict[str, object], is_bound) -> tuple[str, str | None]:
    """Validate a SemanticVerifier response strictly.
    Returns (status, reason) where status is 'accepted' | 'contradicted' | 'refused'.
    - `holds == 'no'` escalates to 'contradicted' (CONFLICTING).
    - Wrong requirement, invalid holds, missing passage, unverified span, or unbound passage -> 'refused'."""
    if not isinstance(answer, VerifierAnswer):
        return "refused", "the verifier returned an invalid response object"
    if answer.requirement and answer.requirement != request.requirement:
        return "refused", f"the verifier answered requirement {answer.requirement!r}, not {request.requirement!r}"
    if answer.holds not in _VALID_HOLDS:
        return "refused", f"the verifier returned invalid holds value {answer.holds!r}"
    if answer.holds == "no":
        return "contradicted", f"the verifier found {request.requirement} contradicted by the passage"
    if answer.holds != "yes":
        return "refused", f"the verifier finds it {answer.holds.replace('_', ' ')}"
    a = candidates.get(answer.passage_id)
    if a is None:
        return "refused", "the verifier cites no authenticated passage"
    span = " ".join(answer.span.split())
    quote_text = " ".join(a.quote.text.split())  # type: ignore[attr-defined]
    if len(span) < 12 or span not in quote_text:
        return "refused", "the verifier's span is not words of the passage it cites"
    if not is_bound(a):
        return "refused", "the verifier's passage is not about the line"
    return "accepted", None


def cardinality_and_subject_problems(proposal: Proposal, question: Question,
                                     quotes: list[tuple[str, Passage]]) -> list[str]:
    """Deterministic Layer C cardinality and subject_kind checks (Phase 4 System Design §3.3)."""
    problems: list[str] = []
    sc = question.subject_context
    subject_kind = question.subject_kind or (sc.subject_kind if sc else None)
    rel_texts = [p.text for purpose, p in quotes if purpose in ("relationship", "continuity")]

    if subject_kind == "entity" and proposal.type == "BASIS_CHANGE":
        problems.append("C: BASIS_CHANGE applies to a metric, not an entity")
    if proposal.type == "RENAMED":
        if question.old.cores and question.new.cores and question.old.cores == question.new.cores:
            problems.append("C: RENAMED requires distinct old and new line names")
    elif proposal.type == "SPLIT":
        multi_new = len(question.new.parts) >= 2 or any(
            re.search(r"\b(?:two|three|four|separate|multiple|\band\b)\b", t, re.I) for t in rel_texts
        )
        if not question.old.names or not multi_new:
            problems.append("C: SPLIT requires one predecessor divided into multiple named successors")
    elif proposal.type == "MERGED":
        multi_old = len(question.old.parts) >= 2 or any(
            re.search(r"\b(?:two|three|four|combined|merged|into\s+(?:one|a\s+single)|\band\b)\b", t, re.I)
            for t in rel_texts
        )
        if not question.new.names or not multi_old:
            problems.append("C: MERGED requires multiple predecessors combined into a successor")
    elif proposal.type == "NEW" and question.old_series is not None:
        problems.append("C: NEW cannot have a predecessor series")
    elif proposal.type == "DISCONTINUED" and question.new_series is not None:
        problems.append("C: DISCONTINUED cannot have a successor series")
    return problems
