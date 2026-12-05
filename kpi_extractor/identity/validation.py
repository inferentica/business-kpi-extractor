"""Semantic validation of identity proposals, in three separate layers (Phase 3 closure review, owner 2026-12-05).

The first validator (`identity.proposals.validate`) accepted a relationship quotation only when the resolver's own cue
patterns recognised it. On the live experiment it refused 23 of 23 decided proposals, 19 of them correct. This module
keeps every deterministic safeguard and separates three questions:

A. Authenticity (deterministic): the document is one of the question's (the issuer's), the quotation is found verbatim
   at its place, and the document was disclosed no later than the decision's cutoff.
B. Sufficiency: whether the authenticated passages establish what the proposed type needs, requirement by requirement
   (`REQUIREMENTS`): the subject, the change, the old and new definition, the basis. A requirement is met either by the
   deterministic recognizer (the resolver's cues, definition patterns) or, where those are silent, by a bounded
   independent verifier (`SemanticVerifier`) that is asked one requirement at a time about the authenticated passages
   only. It never sees the proposer's type, conclusion, explanation or confidence. Its answer counts only when the span
   it cites is verbatim in a passage that is bound to the subject (it names the old or the new line, or for a basis
   requirement it is a breakdown-wide statement). Hard negatives stay deterministic and win: another measure, another
   period, balance-sheet or tax topics, a change beside continuity, conflicting issuer statements left out.
C. Registry consistency (deterministic): the type's shape, the authority (`model:<proposal_id>`, never an owner), the
   definition and basis context of a change, the period, the related measures that must be decided alike, and the
   historical state (known from the latest document cited; nothing disclosed after the cutoff).

Not accepted as proof: that a quotation exists and names the line; the model's conclusion or confidence; matching
figures. The output is the same `Resolution` the deterministic resolver produces, so `identity.decisions.request_sections`
turns either into registry requests (one interface; `identity.assist`)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Protocol

from .passages import Passage, SourceText
from .proposals import (_CHANGE_KINDS, _NUMBER_REASON, Proposal, ProposedQuote, _locate, _names_both, _same_definition,
                        _wrong_measure, _wrong_period)
from .resolver import CONFLICTING, DECIDED, PROPOSED, UNRESOLVED, Question, Resolution
from .statements import (_GROUP, _OFF_TOPIC, _ON_TOPIC, BASIS, BEGUN, CORRECTION, ENDED, MEMBERSHIP, MERGE, RENAME, SCOPE,
                         SPLIT, UNCHANGED, defines, kinds_of)

VALIDATOR_VERSION = "identity-validation-v2"


@dataclass(frozen=True)
class Requirement:
    """One thing a relationship type needs its evidence to establish."""
    name: str
    purposes: tuple[str, ...]          # the quotation purposes that may carry it
    kinds: frozenset[str]              # statement kinds that satisfy it deterministically
    ask: str                           # the verifier's question ({old}, {new} are the lines' names)
    breakdown_wide: bool = False       # a statement about the whole breakdown may carry it (basis only)
    verifiable: bool = True            # whether the independent verifier may establish it (never continuity)


_R = Requirement
CHANGE_OF = {
    "REDEFINED": _R("scope_change", ("relationship",), frozenset({SCOPE}),
                    "Does the passage state that what {new} includes changed, naming what was added to or removed from it?"),
    "RECLASSIFIED": _R("membership_change", ("relationship",), frozenset({MEMBERSHIP, SCOPE}),
                       "Does the passage state that a business, product or activity moved from {old} to {new} (or out of "
                       "{old})?"),
    "BASIS_CHANGE": _R("basis_change", ("relationship", "basis"), frozenset({BASIS}),
                       "Does the passage state that the way the segment figures are measured or presented changed (for "
                       "example gross or net of inter-segment amounts, an allocation method, an accounting basis)?",
                       breakdown_wide=True),
    "SPLIT": _R("split", ("relationship",), frozenset({SPLIT}),
                "Does the passage state that {old} was divided into separate lines, naming them?"),
    "MERGED": _R("merger", ("relationship",), frozenset({MERGE}),
                 "Does the passage state that two or more lines, including {old}, were combined into {new}?"),
    "NEW": _R("begun", ("relationship", "new_definition"), frozenset({BEGUN}),
              "Does the passage state that the company began reporting {new} as a new line?"),
    "DISCONTINUED": _R("ended", ("relationship",), frozenset({ENDED}),
                       "Does the passage state that {old} is no longer reported as a separate line?"),
    "RENAMED": _R("rename", ("relationship",), frozenset({RENAME}),
                  "Does the passage state that {old} is now reported under the name {new}?"),
    # Continuity joins two series: only the deterministic recognizer establishes it (a stated "unchanged", or the old
    # definition repeated word for word), never the verifier, so no verifier answer can make a false merge.
    "SAME": _R("unchanged", ("relationship", "continuity"), frozenset({UNCHANGED, CORRECTION}),
               "Does the passage state that {new} has the same composition and definition as {old} had?", verifiable=False),
}
UNCHANGED_SCOPE = _R("unchanged", ("continuity", "relationship"), frozenset({UNCHANGED, CORRECTION}),
                     "Does the passage state that {new} has the same composition and definition as {old} had?",
                     verifiable=False)
OLD_DEFINITION = _R("old_definition", ("old_definition", "definition", "scope"), frozenset(),
                    "Does the passage state what {old} includes or how it is measured?")
NEW_DEFINITION = _R("new_definition", ("new_definition", "definition", "scope"), frozenset(),
                    "Does the passage state what {new} includes or how it is measured?")
# What each type needs. A rename keeps the scope: its continuity is stated, or the two definitions are the same words.
REQUIREMENTS: dict[str, tuple[Requirement, ...]] = {
    "SAME": (CHANGE_OF["SAME"],),
    "RENAMED": (CHANGE_OF["RENAMED"], UNCHANGED_SCOPE),
    "REDEFINED": (CHANGE_OF["REDEFINED"], OLD_DEFINITION, NEW_DEFINITION),
    "RECLASSIFIED": (CHANGE_OF["RECLASSIFIED"],),
    "BASIS_CHANGE": (CHANGE_OF["BASIS_CHANGE"], OLD_DEFINITION, NEW_DEFINITION),
    "SPLIT": (CHANGE_OF["SPLIT"], NEW_DEFINITION),
    "MERGED": (CHANGE_OF["MERGED"],),
    "NEW": (CHANGE_OF["NEW"],),
    "DISCONTINUED": (CHANGE_OF["DISCONTINUED"],),
}
_CONTINUITY = {"SAME", "RENAMED"}


@dataclass(frozen=True)
class VerifierPassage:
    id: str
    document: str
    text: str


@dataclass(frozen=True)
class VerifierRequest:
    """One requirement, the subject's names and the authenticated passages: nothing of the proposer's answer."""
    requirement: str
    question: str
    old_names: tuple[str, ...]
    new_names: tuple[str, ...]
    passages: tuple[VerifierPassage, ...]


@dataclass(frozen=True)
class VerifierAnswer:
    holds: str                 # "yes" | "no" | "not_stated"
    passage_id: str = ""
    span: str = ""             # the words of that passage that establish it, verbatim


class SemanticVerifier(Protocol):
    def verify(self, request: VerifierRequest) -> VerifierAnswer: ...


@dataclass
class Authentic:
    index: int
    quote: ProposedQuote
    passage: Passage
    source: SourceText
    names_old: bool
    names_new: bool
    kinds: frozenset[str]


@dataclass
class Report:
    """What each layer found; kept with the decision and in evaluation rows."""
    version: str = VALIDATOR_VERSION
    authentic: list[int] = field(default_factory=list)
    authenticity: list[str] = field(default_factory=list)       # layer A refusals
    requirements: dict[str, str] = field(default_factory=dict)   # name -> deterministic | verified | missing | refused: why
    sufficiency: list[str] = field(default_factory=list)        # layer B refusals (hard negatives included)
    consistency: list[str] = field(default_factory=list)        # layer C problems
    verifier_calls: int = 0
    known_from: str | None = None
    related_measures: list[str] = field(default_factory=list)

    def refused(self) -> list[str]:
        return self.authenticity + self.sufficiency + self.consistency


def _issuer(question: Question, source: SourceText) -> bool:
    """The document is the question's company's (when the source says whose it is)."""
    owner = (source.meta or {}).get("company_id")
    return owner in (None, "", question.company_id)


def authenticate(proposal: Proposal, question: Question, cutoff: str | None = None) -> tuple[list[Authentic], list[str]]:
    """Layer A: each quotation found verbatim at its place, in a document of the question that is the issuer's and was
    disclosed by the cutoff."""
    out, refused = [], []
    for index, quote in enumerate(proposal.quotations):
        source = question.sources.get(quote.document)
        if source is None:
            refused.append(f"A: {quote.purpose}: cites a document outside the question ({quote.document})")
            continue
        if not _issuer(question, source):
            refused.append(f"A: {quote.purpose}: {quote.document} is another company's document")
            continue
        if cutoff and source.disclosed_at and source.disclosed_at[:10] > cutoff[:10]:
            refused.append(f"A: {quote.purpose}: {quote.document} was disclosed {source.disclosed_at[:10]}, after the "
                           f"cutoff {cutoff[:10]}")
            continue
        passage = _locate(quote, source)
        if passage is None:
            refused.append(f"A: {quote.purpose}: not found verbatim at its location in {quote.document}")
            continue
        out.append(Authentic(index, quote, passage, source, bool(question.old.found_in(quote.text)),
                             bool(question.new.found_in(quote.text)), kinds_of(quote.text)))
    return out, refused


def _bound(a: Authentic, requirement: Requirement, question: Question) -> bool:
    """The passage is about the subject: it names the line the requirement concerns (either line for a change), or, for
    a basis requirement, it is a statement about the whole breakdown."""
    if requirement is OLD_DEFINITION:
        return a.names_old
    if requirement is NEW_DEFINITION:
        return a.names_new
    if a.names_old or a.names_new:
        return True
    return requirement.breakdown_wide and bool(_GROUP.search(a.quote.text))


def _hard_negative(a: Authentic, question: Question, type_: str) -> str | None:
    """Deterministic reasons a passage can never support the proposal, whatever any reader says of it."""
    text, purpose = a.quote.text, a.quote.purpose
    if (other := _wrong_measure(text, question.measure)) is not None and purpose != "conflict":
        return f"{purpose}: is about {other.replace('_', ' ')}, not the series' {question.measure.replace('_', ' ')}"
    if purpose in ("relationship", "continuity") and (years := _wrong_period(text, question.period)):
        return f"{purpose}: dates itself to {', '.join(map(str, years))}, not the period's fiscal year"
    if _OFF_TOPIC.search(text) and not _ON_TOPIC.search(text):
        return f"{purpose}: is about balance-sheet, tax or compensation items, not the line's reported figures"
    if type_ in _CONTINUITY and purpose in ("relationship", "continuity") and a.kinds & _CHANGE_KINDS:
        return f"{purpose}: states a change ({', '.join(sorted(a.kinds & _CHANGE_KINDS))}), which contradicts {type_}"
    if type_ not in _CONTINUITY and purpose == "relationship" and UNCHANGED in a.kinds and not a.kinds & _CHANGE_KINDS:
        return "relationship: the passage says the line was not affected"
    return None


def _deterministic(requirement: Requirement, a: Authentic, question: Question, proposal: Proposal) -> bool:
    """Whether the resolver's own reading already establishes the requirement from this passage."""
    if requirement is OLD_DEFINITION:
        return defines(a.quote.text, question.old)
    if requirement is NEW_DEFINITION:
        return defines(a.quote.text, question.new)
    if requirement.name == "rename" and not (_names_both(a.quote.text, question)
                                             or re.search(r"\bformerly\b", a.quote.text, re.I)):
        return False
    if requirement.name == "unchanged" and _same_definition(a.quote, proposal, question):
        return True
    return bool(a.kinds & requirement.kinds)


def _format(requirement: Requirement, question: Question) -> str:
    return requirement.ask.format(old=question.old.names[0] if question.old.names else "the old line",
                                  new=question.new.names[0] if question.new.names else "the new line")


def _verified(answer: VerifierAnswer, candidates: dict[str, Authentic], requirement: Requirement,
              question: Question) -> str | None:
    """None when the verifier's answer establishes the requirement; otherwise why not. The span must be words of the
    passage it names, and that passage must be bound to the subject; "no" and "not_stated" establish nothing."""
    if answer.holds != "yes":
        return f"the verifier finds it {answer.holds.replace('_', ' ')}"
    a = candidates.get(answer.passage_id)
    if a is None:
        return "the verifier cites no authenticated passage"
    span = " ".join(answer.span.split())
    if len(span) < 12 or span not in " ".join(a.quote.text.split()):
        return "the verifier's span is not words of the passage it cites"
    if not _bound(a, requirement, question):
        return "the verifier's passage is not about the line"
    return None


def sufficiency(proposal: Proposal, question: Question, authentic: list[Authentic],
                verifier: SemanticVerifier | None, report: Report) -> tuple[list[tuple[str, Passage]], bool]:
    """Layer B: each requirement of the proposed type, met deterministically or by the verifier on bound passages."""
    usable: list[Authentic] = []
    for a in authentic:
        if (why := _hard_negative(a, question, proposal.type)) is not None:
            report.sufficiency.append(f"B: {why}")
            continue
        usable.append(a)
    quotes: list[tuple[str, Passage]] = []
    met_all = True
    for requirement in REQUIREMENTS[proposal.type]:
        offered = [a for a in usable if a.quote.purpose in requirement.purposes]
        how = next((("deterministic", a) for a in offered
                    if _bound(a, requirement, question) and _deterministic(requirement, a, question, proposal)), None)
        if how is None and verifier is not None and requirement.verifiable:
            bound = [a for a in offered if _bound(a, requirement, question)]
            if bound:
                candidates = {f"p{a.index}": a for a in bound}
                request = VerifierRequest(requirement.name, _format(requirement, question), tuple(question.old.names),
                                          tuple(question.new.names),
                                          tuple(VerifierPassage(pid, a.quote.document, a.quote.text)
                                                for pid, a in candidates.items()))
                report.verifier_calls += 1
                answer = verifier.verify(request)
                why = _verified(answer, candidates, requirement, question)
                if why is None:
                    how = ("verified", candidates[answer.passage_id])
                else:
                    report.sufficiency.append(f"B: {requirement.name}: {why}")
        if how is None:
            met_all = False
            unbound = [a for a in offered if not _bound(a, requirement, question)]
            report.requirements[requirement.name] = "missing" + (
                " (offered passages are not about the line)" if unbound and len(unbound) == len(offered) else
                "" if offered else " (no passage offered)")
            continue
        kind, a = how
        report.requirements[requirement.name] = kind
        # The change's own passage is the decision's relationship quotation (the backend requires one); definitions keep
        # their side; a stated continuity stays continuity.
        purpose = {"old_definition": "old_definition", "new_definition": "new_definition"}.get(
            requirement.name, "continuity" if requirement.name == "unchanged" and a.quote.purpose == "continuity" else
            "relationship")
        if (purpose, a.passage) not in quotes:
            quotes.append((purpose, a.passage))
    return quotes, met_all


def consistency(proposal: Proposal, question: Question, quotes: list[tuple[str, Passage]], report: Report,
                cutoff: str | None) -> list[str]:
    """Layer C: what the registry requires of any decision, checked here before a request is built."""
    problems = []
    if proposal.type not in REQUIREMENTS:
        problems.append(f"C: {proposal.type} is not a decided type")
    if question.old_series is not None and question.new_series is not None and question.old_series == question.new_series \
            and proposal.type not in ("SAME", "REDEFINED", "BASIS_CHANGE"):
        problems.append(f"C: {proposal.type} needs two series; the question's old and new series are one")
    if proposal.type in ("REDEFINED", "BASIS_CHANGE"):
        have = {purpose for purpose, _ in quotes}
        if not {"old_definition", "new_definition"} <= have:
            problems.append("C: a change records the old and the new definition (definition and basis context)")
    days = sorted(filter(None, (question.sources[p.source].disclosed_at for _, p in quotes
                                if p.source in question.sources)))
    report.known_from = days[-1] if days else None
    if cutoff and report.known_from and report.known_from[:10] > cutoff[:10]:
        problems.append(f"C: the decision would be known from {report.known_from[:10]}, after the cutoff")
    if question.registry is not None and question.new_series is not None:
        related = getattr(question.registry, "related_measures", None)
        if callable(related):
            report.related_measures = [f"{g}.{k}" for g, k in related(*question.new_series)]
    return problems


def _omitted_conflicts(proposal: Proposal, question: Question, quotes: list[tuple[str, Passage]]) -> list[str]:
    """Issuer statements in the question's documents against the proposal that it did not cite (deterministic)."""
    from .resolver import _change_type, _statements
    cited = {passage.text for _, passage in quotes}
    continuity = proposal.type in _CONTINUITY
    against = []
    for statement in _statements(question):
        if any(statement.passage.text in c or c in statement.passage.text for c in cited):
            continue
        changed = _change_type(statement)
        if continuity and changed is not None:
            against.append(f"the issuer states a {changed} of the line: {statement.passage.text[:200]}")
        elif not continuity and UNCHANGED in statement.kinds and not statement.changes and statement.old:
            against.append(f"the issuer states the line unchanged: {statement.passage.text[:200]}")
    return against


def validate_v2(proposal: Proposal, question: Question, verifier: SemanticVerifier | None = None,
                cutoff: str | None = None) -> tuple[Resolution, Report]:
    """What the proposal establishes, through the three layers. Without a verifier only deterministic recognition can
    meet a requirement (the first validator's coverage, with the layers reported apart)."""
    report = Report()
    base = dict(method="model_assisted", missing=list(proposal.missing_evidence), questions=list(proposal.open_questions),
                conflicting=list(proposal.conflicting_evidence))
    if proposal.type == "UNCERTAIN":
        return Resolution(UNRESOLVED, rationale="the proposal abstains", **base), report
    authentic, report.authenticity = authenticate(proposal, question, cutoff)
    report.authentic = [a.index for a in authentic]
    quotes, met = sufficiency(proposal, question, authentic, verifier, report)
    if proposal.type in _CONTINUITY and proposal.conflicting_evidence:
        report.sufficiency.append("B: continuity proposed beside its own conflicting evidence")
        return Resolution(CONFLICTING, proposed=proposal.type, rationale="proposal refused: its own conflicting evidence",
                          quotes=quotes, **base), report
    if quotes and (against := _omitted_conflicts(proposal, question, quotes)):
        report.sufficiency.append("B: the documents hold issuer statements against the proposal")
        return Resolution(CONFLICTING, proposed=proposal.type, rationale="proposal refused: conflicting issuer statements",
                          quotes=quotes, **{**base, "conflicting": base["conflicting"] + against}), report
    report.consistency = consistency(proposal, question, quotes, report, cutoff)
    missing = [name for name, how in report.requirements.items() if how.startswith("missing")]
    if not met or report.consistency:
        why = "; ".join([f"{name} not established" for name in missing] + report.consistency) or "not established"
        if _NUMBER_REASON.search(proposal.explanation):
            why += "; matching figures never establish identity"
        outcome = PROPOSED if quotes else UNRESOLVED
        return Resolution(outcome, proposed=proposal.type, rationale=f"proposal not accepted: {why}", quotes=quotes,
                          **{**base, "missing": base["missing"] + missing}), report
    decided = Resolution(DECIDED, proposal.type, proposed=proposal.type, decided_by=f"model:{proposal.proposal_id}",
                         quotes=quotes, rationale=proposal.explanation[:1000], **base)
    if not decided.complete:      # the backend's quotation rule, checked here first
        decided.outcome, decided.type, decided.decided_by = PROPOSED, "UNCERTAIN", None
        decided.missing.append("the quotations the backend requires for this type")
    return decided, report


__all__ = ["REQUIREMENTS", "Requirement", "SemanticVerifier", "VerifierAnswer", "VerifierPassage", "VerifierRequest",
           "Report", "authenticate", "sufficiency", "consistency", "validate_v2", "VALIDATOR_VERSION"]

