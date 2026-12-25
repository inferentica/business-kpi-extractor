"""Semantic validation v2.2 requirement-authority matrix, verifier contract, canonical measure binding,
and deterministic cardinality guards (`P4-04`, `B2-C2`, `B2-C3`)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from .statements import core

if TYPE_CHECKING:
    from .passages import Passage
    from .proposals import Proposal
    from .resolver import Question

# 4-tier requirement-authority matrix (Phase 4 System Design §3.3; fail-closed for unknown requirements)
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


def requirement_authority(name: str) -> str | None:
    """Return the registered authority tier for `name`, or None (fail-closed) if unregistered (B2-C2 §5.3)."""
    return AUTHORITY_TIERS.get(name)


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
    """One requirement, verified economic context, and authenticated passages: never the proposer's conclusion."""
    requirement: str
    question: str
    old_names: tuple[str, ...]
    new_names: tuple[str, ...]
    passages: tuple[VerifierPassage, ...]
    subject_kind: str | None = None
    measure_family: str | None = None
    canonical_metric: str | None = None
    old_canonical_metric: str | None = None
    new_canonical_metric: str | None = None
    old_definition: str | None = None
    new_definition: str | None = None
    old_basis: str | None = None
    new_basis: str | None = None
    unit: str | None = None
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
                             candidates: dict[str, object], is_bound, *, strict: bool = False) -> tuple[str, str | None]:
    """Validate a SemanticVerifier response strictly (B2-C2 §5.4, B2-F1).
    Returns (status, reason) where status is 'accepted' | 'contradicted' | 'refused':
    - Unregistered or non-BOUNDED_VERIFIER requirement -> 'refused'.
    - All fields (`holds`, `passage_id`, `span`, `requirement`, `reason`) are type-checked before use so
      malformed or unhashable payloads never raise uncontrolled exceptions.
    - In strict mode, `answer.requirement` MUST be a string matching `request.requirement` exactly;
      in legacy compatibility mode (`strict=False`), an empty/None requirement is permitted while any
      mismatched or non-string requirement is refused.
    - `holds == 'no'` escalates to 'contradicted' (CONFLICTING) ONLY when backed by an authenticated,
      subject-bound passage and verbatim span; unsupported/malformed negative answers return 'refused'.
    - `holds == 'yes'` requires an authenticated, subject-bound passage and verbatim span (>=12 chars)."""
    if requirement_authority(request.requirement) != BOUNDED_VERIFIER:
        return "refused", f"requirement {request.requirement!r} is not authorized for bounded verification"
    if not isinstance(answer, VerifierAnswer):
        return "refused", "the verifier returned an invalid response object"
    if answer.requirement is not None and not isinstance(answer.requirement, str):
        return "refused", f"the verifier returned invalid requirement type {type(answer.requirement).__name__}"
    if strict:
        if not answer.requirement or answer.requirement != request.requirement:
            return "refused", f"the verifier did not bind requirement {request.requirement!r} (got {answer.requirement!r})"
    elif answer.requirement and answer.requirement != request.requirement:
        return "refused", f"the verifier answered requirement {answer.requirement!r}, not {request.requirement!r}"
    if not isinstance(answer.holds, str) or answer.holds not in _VALID_HOLDS:
        return "refused", f"the verifier returned invalid holds value {answer.holds!r}"
    if not isinstance(answer.passage_id, str):
        return "refused", f"the verifier returned invalid passage_id type {type(answer.passage_id).__name__}"
    if not isinstance(answer.span, str):
        return "refused", f"the verifier returned invalid span type {type(answer.span).__name__}"
    if answer.holds == "not_stated":
        return "refused", "the verifier finds it not stated"

    a = candidates.get(answer.passage_id)
    span = " ".join(answer.span.split())
    valid_support = (
        a is not None
        and len(span) >= 12
        and span in " ".join(a.quote.text.split())  # type: ignore[attr-defined]
        and is_bound(a)
    )
    if answer.holds == "no":
        if valid_support:
            return "contradicted", f"the verifier found {request.requirement} contradicted by the passage"
        return "refused", f"the verifier returned an unsupported negative response for {request.requirement}"
    if a is None:
        return "refused", "the verifier cites no authenticated passage"
    if len(span) < 12 or span not in " ".join(a.quote.text.split()):  # type: ignore[attr-defined]
        return "refused", "the verifier's span is not words of the passage it cites"
    if not is_bound(a):
        return "refused", "the verifier's passage is not about the line"
    return "accepted", None


# Canonical same-family metric patterns (B2-C3 §6.2)
_CANONICAL_FAMILY_PATTERNS: dict[str, dict[str, re.Pattern[str]]] = {
    "operating_income": {
        "adjusted_ebitda": re.compile(r"\badjusted\s+ebitda\b", re.I),
        "adjusted_ebita": re.compile(r"\badjusted\s+ebita\b", re.I),
        "ebitda": re.compile(r"(?<!adjusted\s)\bebitda\b", re.I),
        "adjusted_operating_income": re.compile(r"\badjusted\s+operating\s+(?:income|profit)\b", re.I),
        "operating_income": re.compile(r"(?<!adjusted\s)\b(?:operating\s+(?:income|profit|loss)|segment\s+(?:operating\s+)?(?:income|profit))\b", re.I),
    },
    "margin": {
        "gross_margin": re.compile(r"\bgross\s+margin\b", re.I),
        "operating_margin": re.compile(r"\boperating\s+margin\b", re.I),
        "ebitda_margin": re.compile(r"\bebitda\s+margin\b", re.I),
        "net_margin": re.compile(r"\bnet\s+(?:income\s+|profit\s+)?margin\b", re.I),
    },
    "cash_flow": {
        "free_cash_flow": re.compile(r"\bfree\s+cash\s+flows?\b", re.I),
        "operating_cash_flow": re.compile(r"\b(?:operating\s+cash\s+flows?|cash\s+(?:provided\s+by|from)\s+operating\s+activities)\b", re.I),
    },
    "users": {
        "paying_users": re.compile(r"\b(?:paying\s+users?|paid\s+(?:subscribers?|members?|users?))\b", re.I),
        "active_users": re.compile(r"\b(?:(?:daily|monthly)\s+)?active\s+users?\b|\b(?:dau|mau)s?\b", re.I),
    },
    "units": {
        "units_delivered": re.compile(r"\bunits?\s+(?:delivered|shipped)\b|\bdeliveries\b", re.I),
        "units_sold": re.compile(r"\bunits?\s+sold\b|\bunit\s+sales\b", re.I),
    },
}
_FRAMEWORK_WIDE = re.compile(
    r"\b(?:reportable\s+segments?|segment\s+(?:structure|reporting|reorganization|realignment)|basis\s+of\s+presentation)\b",
    re.I,
)


def wrong_canonical_measure(text: str, measure_family: str | None, canonical_metric: str | None) -> str | None:
    """Return the conflicting canonical metric name when `text` exclusively discusses a DIFFERENT canonical
    metric within the same measure family (B2-C3 §6.2), while allowing framework-wide statements."""
    if not measure_family or not canonical_metric:
        return None
    patterns = _CANONICAL_FAMILY_PATTERNS.get(measure_family)
    if not patterns:
        return None
    target = canonical_metric.strip().lower()
    if target not in patterns:
        return None
    if _FRAMEWORK_WIDE.search(text):
        return None
    mentioned = {name for name, pat in patterns.items() if pat.search(text)}
    if mentioned and target not in mentioned:
        return sorted(mentioned)[0]
    return None


def _distinct_cores(line) -> set[str]:
    parts = getattr(line, "parts", ())
    if parts:
        return {c for part in parts if part and (c := core(part[0]))}
    return {c for n in getattr(line, "names", ()) if (c := core(n))}


def cardinality_and_subject_problems(proposal: Proposal, question: Question,
                                     quotes: list[tuple[str, Passage]]) -> list[str]:
    """Deterministic Layer C cardinality and subject_kind checks using actual distinct subject participants
    rather than broad conjunction wording (B2-C3 §6.1)."""
    problems: list[str] = []
    sc = question.subject_context
    subject_kind = question.subject_kind or (sc.subject_kind if sc else None)
    old_cores = _distinct_cores(question.old)
    new_cores = _distinct_cores(question.new)

    if subject_kind == "entity" and proposal.type == "BASIS_CHANGE":
        problems.append("C: BASIS_CHANGE applies to a metric, not an entity")
    if subject_kind == "metric" and proposal.type == "RECLASSIFIED" and old_cores and old_cores == new_cores:
        problems.append("C: RECLASSIFIED on a metric series with unchanged line name is a scope change (REDEFINED), not RECLASSIFIED")
    if proposal.type == "RECLASSIFIED":
        if len(old_cores) >= 2 and len(new_cores) == 1:
            problems.append("C: RECLASSIFIED cannot combine 2+ predecessors into 1 successor (use MERGED)")
        elif len(old_cores) == 1 and len(new_cores) >= 2:
            problems.append("C: RECLASSIFIED cannot divide 1 predecessor into 2+ successors (use SPLIT)")
    if proposal.type == "RENAMED":
        if not old_cores or not new_cores or old_cores == new_cores:
            problems.append("C: RENAMED requires distinct old and new line names")
    elif proposal.type == "SPLIT":
        if len(old_cores) != 1 or len(new_cores) < 2 or new_cores <= old_cores:
            problems.append("C: SPLIT requires one predecessor divided into at least two distinct named successors")
    elif proposal.type == "MERGED":
        if len(old_cores) < 2 or len(new_cores) != 1 or old_cores <= new_cores:
            problems.append("C: MERGED requires at least two distinct named predecessors combined into one successor")
    elif proposal.type == "NEW":
        if question.old_series is not None or bool(old_cores):
            problems.append("C: NEW cannot have a predecessor series or line")
    elif proposal.type == "DISCONTINUED":
        if question.new_series is not None or bool(new_cores):
            problems.append("C: DISCONTINUED cannot have a successor series or line")
    return problems
