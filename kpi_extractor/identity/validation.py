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
   requirement it is a breakdown-wide statement). Irrelevant passages (another measure or period, balance-sheet or tax
   topics, not about the line) are excluded; contradicting passages about the line (a change beside continuity, "not
   affected" beside a change, a cited conflict, an uncited issuer statement against it) block the decision. The verifier
   is not authorized to establish economic continuity by itself: SAME and a rename's unchanged scope need the
   deterministic recognizer. (It can still contribute to other types, MERGED included, so it is not a guarantee
   against every false merge: the hard negatives and the targets of the evaluation are.)
C. Pre-publication consistency (deterministic): the type's shape, the authority (`model:<proposal_id>`, never an owner),
   the definition and basis context of a change, the related measures that must be decided alike, the historical state
   (known from the latest document cited; nothing disclosed after the cutoff), and the context the safeguards need
   (issuer, disclosure dates, cutoff, measure, period, source roles: unknown is reported, never passed). This is the
   validator's own check, not the registry's acceptance: the registry's verdict comes only from the publication
   boundary (`evals/identity_boundary.py` builds the real request; the backend's local test publishes it).

Not accepted as proof: that a quotation exists and names the line; the model's conclusion or confidence; matching
figures. The output is the same `Resolution` the deterministic resolver produces, so `identity.decisions.request_sections`
turns either into registry requests (one interface; `identity.assist`)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Protocol

from .continuity import (anaphoric_continuity_bound as _anaphoric_bound, changed_conflicts as _changed_conflicts,
                         is_routine_ma_transaction as _is_routine_ma,
                         passage_contradiction as _passage_contradiction,
                         past_old_definition_bound as _past_old_def_bound, subject_kind_of as _subject_kind_of,
                         unchanged_applies_to_measure as _unchanged_applies_to_measure)
from .contracts import (ELIGIBLE, INELIGIBLE, MEASURE_FAMILIES, SUBJECT_KINDS, UNKNOWN, TimestampValue,
                        disclosure_eligibility)
from .passages import Passage, SourceText
from .proposals import (_CHANGE_KINDS, _NUMBER_REASON, MEASURES, Proposal, ProposedQuote, _locate, _names_both,
                        _same_definition, _wrong_measure)
from .resolver import CONFLICTING, DECIDED, ENTITY_CHANGES, PROPOSED, UNRESOLVED, Question, Resolution, _DELTA
from .statements import (_GROUP, is_off_topic, BASIS, BEGUN, CORRECTION, ENDED, MEMBERSHIP, MERGE, RENAME, SCOPE,
                         SPLIT, UNCHANGED, Line, defines, kinds_of, with_document_aliases)
from .temporal import (effective_cutoff_of, eligible_sources, strict_context_problems, target_period_of,
                       temporal_problem)
from .verifier_contract import (AUTHORITY_TIERS, BOUNDED_VERIFIER, DETERMINISTIC_ONLY, OWNER_ONLY,
                                STRONGER_EVIDENCE_REQUIRED, SemanticVerifier, VerifierAnswer, VerifierPassage,
                                VerifierRequest, cardinality_and_subject_problems, format_period_label,
                                opaque_document_map, requirement_authority, validate_verifier_answer,
                                wrong_canonical_measure)

VALIDATOR_VERSION = "identity-validation-v2.2"
_MEASURE_FAMILIES = frozenset(MEASURES)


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
                    "Does the passage state that what {new} includes or how it is defined changed due to a segment or "
                    "reporting-structure change (for example, moving or transferring a business into/out of {new}; "
                    "routine subsidiary or equity-interest acquisitions/sales within an existing segment do not count)?"),
    "RECLASSIFIED": _R("membership_change", ("relationship",), frozenset({MEMBERSHIP, SCOPE}),
                       "Does the passage state that a business, product or activity moved from {old} to {new} (or out of "
                       "{old})?"),
    "BASIS_CHANGE": _R("basis_change", ("relationship", "basis"), frozenset({BASIS}),
                       "Does the passage state that the way the segment figures are measured or presented changed (for "
                       "example gross or net of inter-segment amounts, an allocation method, an accounting basis)?",
                       breakdown_wide=True),
    "SPLIT": _R("split", ("relationship",), frozenset({SPLIT}),
                "Does the passage state that {old} (or the prior single/combined segment) was divided or realigned into separate named lines ({new})?"),
    "MERGED": _R("merger", ("relationship",), frozenset({MERGE}),
                 "Does the passage state that two or more lines, including {old}, were combined into {new}?"),
    "NEW": _R("begun", ("relationship", "new_definition"), frozenset({BEGUN}),
              "Does the passage state that the company began reporting, presenting, recognizing, or providing {new} as a new line or metric?"),
    "DISCONTINUED": _R("ended", ("relationship",), frozenset({ENDED}),
                       "Does the passage state that {old} is no longer reported as a separate continuing line (for "
                       "example, eliminated, ceased operations, reported as discontinued operations, or its sale, "
                       "divestiture, spin-off, or separation was completed — not merely planned or announced)?"),
    "RENAMED": _R("rename", ("relationship",), frozenset({RENAME}),
                  "Does the passage state that {old} is now reported under the name {new}?"),
    # Continuity joins two series: only the deterministic recognizer establishes it (a stated "unchanged", or the old
    # definition repeated word for word), never the verifier: the verifier is not authorized to establish economic continuity by itself.
    "SAME": _R("unchanged", ("relationship", "continuity"), frozenset({UNCHANGED, CORRECTION}),
               "Does the passage state that {new} has the same composition and definition as {old} had?", verifiable=False),
}
UNCHANGED_SCOPE = _R("unchanged", ("continuity", "relationship"), frozenset({UNCHANGED, CORRECTION}),
                     "Does the passage state that {new} has the same composition and definition as {old} had?",
                     verifiable=False)
OLD_DEFINITION = _R("old_definition", ("old_definition", "definition", "scope"), frozenset(),
                    "Does the passage state what {old} includes, where it was reported, or how it was defined or measured?")
NEW_DEFINITION = _R("new_definition", ("new_definition", "definition", "scope"), frozenset(),
                    "Does the passage state what {new} includes, where it is reported, or how it is now defined, refined, or measured?")
# What each type needs (matching Resolution.complete and registry.relationship_problem): every change type requires both
# definitions, NEW requires new_definition, DISCONTINUED requires old_definition, and a rename keeps unchanged scope.
REQUIREMENTS: dict[str, tuple[Requirement, ...]] = {
    "SAME": (CHANGE_OF["SAME"],),
    "RENAMED": (CHANGE_OF["RENAMED"], UNCHANGED_SCOPE),
    "REDEFINED": (CHANGE_OF["REDEFINED"], OLD_DEFINITION, NEW_DEFINITION),
    "RECLASSIFIED": (CHANGE_OF["RECLASSIFIED"], OLD_DEFINITION, NEW_DEFINITION),
    "BASIS_CHANGE": (CHANGE_OF["BASIS_CHANGE"], OLD_DEFINITION, NEW_DEFINITION),
    "SPLIT": (CHANGE_OF["SPLIT"], OLD_DEFINITION, NEW_DEFINITION),
    "MERGED": (CHANGE_OF["MERGED"], OLD_DEFINITION, NEW_DEFINITION),
    "NEW": (CHANGE_OF["NEW"], NEW_DEFINITION),
    "DISCONTINUED": (CHANGE_OF["DISCONTINUED"], OLD_DEFINITION),
}
_CONTINUITY = {"SAME", "RENAMED"}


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
    verifier_answers: list[dict] = field(default_factory=list)  # requirement, holds, passage, span, accepted, why
    context: dict[str, str] = field(default_factory=dict)       # check -> checked | unknown (never counted as passed)
    contradictions: list[str] = field(default_factory=list)     # material conflicting passages (they block)
    known_from: str | None = None
    related_measures: list[str] = field(default_factory=list)

    def refused(self) -> list[str]:
        return self.authenticity + self.sufficiency + self.consistency


def _issuer(question: Question, source: SourceText) -> bool:
    """The document is the question's company's (when the source says whose it is)."""
    owner = (source.meta or {}).get("company_id")
    return owner in (None, "", question.company_id)


CONTEXT_CHECKS = ("issuer", "disclosure", "cutoff", "measure", "period", "source_roles", "subject_kind")


def _valid_ts(value: object) -> bool:
    if value is None:
        return False
    try:
        ts = TimestampValue.parse(value)  # type: ignore[arg-type]
    except ValueError:
        return False
    return ts is not None and ts.precision != "naive_datetime"


def context_of(question: Question, cutoff: str | None) -> dict[str, str]:
    """Which context-dependent safeguards this question can actually apply. An unknown check is reported as unknown and
    never counted as passed; `validate_v2(strict=True)` refuses to accept a model decision while any is unknown."""
    sources = list(question.sources.values())
    roles = (bool(question.old_sources) and bool(question.new_sources) and set(question.old_sources) != set(question.new_sources)) or any(
        (s.meta or {}).get("role") for s in sources)
    sc = question.subject_context
    measure_family = question.measure or (sc.measure_family if sc else None)
    canonical_metric = question.canonical_metric or (sc.canonical_metric if sc else None)
    measure_ok = bool(measure_family) and measure_family in MEASURE_FAMILIES and (
        measure_family != "other_kpi" or bool(canonical_metric and canonical_metric.strip())
    )
    subject_kind = question.subject_kind or (sc.subject_kind if sc else None)
    period = question.period or (question.temporal.target_period.to_dict() if question.temporal and question.temporal.target_period else None)
    effective_cutoff = effective_cutoff_of(question, cutoff)
    known = {
        "issuer": bool(sources) and all((s.meta or {}).get("company_id") for s in sources),
        "disclosure": bool(sources) and all(_valid_ts(s.disclosed_at) for s in sources),
        "cutoff": _valid_ts(effective_cutoff),
        "measure": measure_ok,
        "period": bool((period or {}).get("fiscal_year")),
        "source_roles": roles,
        "subject_kind": subject_kind in SUBJECT_KINDS,
    }
    return {name: "checked" if known[name] else "unknown" for name in CONTEXT_CHECKS}


def authenticate(proposal: Proposal, question: Question, cutoff: str | None = None, *,
                 strict: bool = False) -> tuple[list[Authentic], list[str]]:
    """Layer A: each quotation found verbatim at its place, in a document of the question that is the issuer's and was
    disclosed by the cutoff. Under strict=True, UNKNOWN disclosure eligibility (missing/naive/same-day-date-only vs
    intraday timestamp cutoff) fails closed."""
    effective_cutoff = effective_cutoff_of(question, cutoff)
    out, refused = [], []
    for index, quote in enumerate(proposal.quotations):
        source = question.sources.get(quote.document)
        if source is None:
            refused.append(f"A: {quote.purpose}: cites a document outside the question ({quote.document})")
            continue
        if not _issuer(question, source):
            refused.append(f"A: {quote.purpose}: {quote.document} is another company's document")
            continue
        if effective_cutoff is None:
            if strict:
                refused.append(f"A: {quote.purpose}: strict validation requires an authoritative cutoff")
                continue
        else:
            status = disclosure_eligibility(source.disclosed_at, effective_cutoff)
            if status == INELIGIBLE:
                refused.append(f"A: {quote.purpose}: {quote.document} was disclosed {source.disclosed_at}, after the "
                               f"cutoff {getattr(effective_cutoff, 'raw', effective_cutoff)}")
                continue
            if strict and status == UNKNOWN:
                refused.append(f"A: {quote.purpose}: {quote.document} disclosure eligibility is unknown "
                               f"({source.disclosed_at!r} vs cutoff {getattr(effective_cutoff, 'raw', effective_cutoff)!r})")
                continue
        passage = _locate(quote, source)
        if passage is None:
            refused.append(f"A: {quote.purpose}: not found verbatim at its location in {quote.document}")
            continue
        old_a, new_a = with_document_aliases(source, question.old), with_document_aliases(source, question.new)
        out.append(Authentic(index, quote, passage, source, bool(old_a.found_in(quote.text)),
                             bool(new_a.found_in(quote.text)), kinds_of(quote.text)))
    return out, refused


def _bound(a: Authentic, requirement: Requirement, question: Question, usable: list[Authentic] | None = None,
           proposal_type: str | None = None) -> bool:
    """The passage is about the subject: it names the line the requirement concerns, or a breakdown-wide basis note."""
    if requirement is OLD_DEFINITION:
        return a.names_old and (a.source.key in question.old_sources or bool(_DELTA.search(a.quote.text))
                                or _past_old_def_bound(a, question, proposal_type))
    if requirement is NEW_DEFINITION:
        return a.names_new and a.source.key in question.new_sources
    if a.names_old or a.names_new or (requirement.name == "unchanged" and usable and _anaphoric_bound(a, usable, question)):
        return True
    return requirement.breakdown_wide and bool(_GROUP.search(a.quote.text))


def _measure_of(question: Question) -> str | None:
    sc = question.subject_context
    return question.measure or (sc.measure_family if sc else None)


def _canonical_metric_of(question: Question) -> str | None:
    sc = question.subject_context
    return question.canonical_metric or (sc.canonical_metric if sc else None)


def _irrelevant(a: Authentic, question: Question, *, strict: bool = False) -> str | None:
    """Why a passage is no evidence about this line's reported figures (excluded, never support, never a conflict)."""
    text, purpose = a.quote.text, a.quote.purpose
    measure = _measure_of(question)
    canonical = _canonical_metric_of(question)
    sk = _subject_kind_of(question)
    # Entity-level structural questions (SPLIT/MERGED/RECLASSIFIED/DISCONTINUED/NEW/RENAMED; Layer C forbids BASIS_CHANGE)
    # describe the business/segment entity itself rather than a single metric's measurement basis.
    if sk != "entity" and (other := _wrong_measure(text, measure)) is not None:
        arr_self = (measure == "other_kpi" and sk == "metric" and bool(canonical)
                    and bool(re.search(r"(?:^|_)arr(?:_|$)|recurring_revenue", canonical, re.I))
                    and other in ("revenue", "users", "operating_scale_and_activity")
                    and (a.names_old or a.names_new)
                    and (purpose in ("old_definition", "new_definition", "definition", "relationship")
                         and (defines(text, with_document_aliases(a.source, question.old), measure="revenue")
                              or defines(text, with_document_aliases(a.source, question.new), measure="revenue")
                              or bool(a.kinds))))
        if not arr_self:
            return f"{purpose}: is about {other.replace('_', ' ')}, not the series' {(measure or '').replace('_', ' ')}"
    if (other_canon := wrong_canonical_measure(text, measure, canonical)) is not None:
        return f"{purpose}: is about {other_canon.replace('_', ' ')}, not {(canonical or '').replace('_', ' ')}"
    if (problem := temporal_problem(text, purpose, question, a.source, a.passage, strict=strict)) is not None:
        return problem
    if is_off_topic(text, measure, _subject_kind_of(question)):
        return f"{purpose}: is about balance-sheet, tax or compensation items, not the line's reported figures"
    return None


def _contradiction(a: Authentic, type_: str, question: Question) -> str | None:
    return _passage_contradiction(a, type_, question, _CHANGE_KINDS, _CONTINUITY)


def _deterministic(requirement: Requirement, a: Authentic, question: Question, proposal: Proposal,
                   usable: list[Authentic] | None = None) -> bool:
    """Whether the resolver's own reading already establishes the requirement from this passage."""
    if requirement is OLD_DEFINITION:
        return defines(a.quote.text, with_document_aliases(a.source, question.old), measure=_measure_of(question)) or (
            proposal.type in ENTITY_CHANGES and a.names_old and bool(_DELTA.search(a.quote.text))
            and bool(a.kinds & (_CHANGE_KINDS | {SPLIT, MERGE})))
    if requirement is NEW_DEFINITION:
        return defines(a.quote.text, with_document_aliases(a.source, question.new), measure=_measure_of(question)) or (
            proposal.type in ENTITY_CHANGES and a.names_new and bool(_DELTA.search(a.quote.text))
            and bool(a.kinds & (_CHANGE_KINDS | {SPLIT, MERGE})))
    if requirement.name == "rename" and not (_names_both(a.quote.text, question)
                                             or re.search(r"\bformerly\b", a.quote.text, re.I)):
        return False
    if requirement.name == "unchanged":
        # CRITICAL safety: compare ONLY against authenticated, cutoff-eligible passages from old_sources
        # (never raw unauthenticated proposal.quotations).
        if defines(a.quote.text, question.new) and usable is not None:
            from .proposals import _definition_text
            mine = _definition_text(a.quote.text, question.new)
            if any(other.source.key != a.source.key and other.source.key in question.old_sources
                   and defines(other.quote.text, question.old)
                   and _definition_text(other.quote.text, question.old) == mine
                   for other in usable):
                return True
        elif usable is None and _same_definition(a.quote, proposal, question):
            return True
        if not (a.kinds & requirement.kinds):
            return False
        if UNCHANGED in a.kinds and CORRECTION not in a.kinds:
            return _unchanged_applies_to_measure(
                a.quote.text, _measure_of(question), _canonical_metric_of(question),
                subject_kind=_subject_kind_of(question),
            )
        return True
    return bool(a.kinds & requirement.kinds)


def _format(requirement: Requirement, question: Question) -> str:
    return requirement.ask.format(old=question.old.names[0] if question.old.names else "the old line",
                                  new=question.new.names[0] if question.new.names else "the new line")


def _build_verifier_request(requirement: Requirement, question: Question,
                            candidates: dict[str, Authentic], usable: list[Authentic]) -> VerifierRequest:
    sc = question.subject_context
    doc_map = opaque_document_map([a.quote.document for a in candidates.values()])
    passages = tuple(
        VerifierPassage(
            id=pid, document=doc_map[a.quote.document], text=a.quote.text,
            source_role=(a.source.meta or {}).get("role"), disclosed_at=a.source.disclosed_at,
            reporting_period=format_period_label(a.source.reporting_period),
        )
        for pid, a in candidates.items()
    )
    old_def = next((a.quote.text for a in usable if a.source.key in question.old_sources and defines(a.quote.text, question.old)), None)
    new_def = next((a.quote.text for a in usable if a.source.key in question.new_sources and defines(a.quote.text, question.new)), None)
    canonical = _canonical_metric_of(question)
    basis_ref = sc.basis_ref if sc else None
    return VerifierRequest(
        requirement=requirement.name, question=_format(requirement, question),
        old_names=tuple(question.old.names), new_names=tuple(question.new.names), passages=passages,
        subject_kind=_subject_kind_of(question), measure_family=_measure_of(question),
        canonical_metric=canonical, old_canonical_metric=canonical, new_canonical_metric=canonical,
        old_definition=old_def or (sc.definition_ref if sc else None),
        new_definition=new_def or (sc.definition_ref if sc else None),
        old_basis=basis_ref, new_basis=basis_ref, unit=sc.unit if sc else None,
        target_period=format_period_label(target_period_of(question) or question.period),
        observation_period=format_period_label(question.temporal.observation_period if question.temporal else None),
        purpose=requirement.purposes[0], authority_tier=requirement_authority(requirement.name) or DETERMINISTIC_ONLY,
    )


def sufficiency(proposal: Proposal, question: Question, authentic: list[Authentic],
                verifier: SemanticVerifier | None, report: Report, *,
                strict: bool = False) -> tuple[list[tuple[str, Passage]], bool]:
    """Layer B: each requirement of the proposed type, met deterministically or by the verifier on bound passages."""
    usable: list[Authentic] = []
    for a in authentic:
        if (why := _irrelevant(a, question, strict=strict)) is not None:          # no evidence either way: excluded
            if "undated passage" in why and (contra := _contradiction(a, proposal.type, question)) is not None:
                report.contradictions.append(contra)
            else:
                report.sufficiency.append(f"B: {why}")
            continue
        if (why := _contradiction(a, proposal.type, question)) is not None:  # evidence against: recorded, and it blocks
            report.contradictions.append(why)
            continue
        if a.quote.purpose == "conflict":                          # cited as conflicting, but not about the line
            report.sufficiency.append("B: conflict: the cited passage does not name the line")
            continue
        usable.append(a)
    quotes: list[tuple[str, Passage]] = []
    met_all = True
    for requirement in REQUIREMENTS[proposal.type]:
        req_purpose = requirement.purposes[0]
        offered = sorted(
            (a for a in usable
             if temporal_problem(a.quote.text, req_purpose, question, a.source, a.passage, strict=strict) is None),
            key=lambda a: a.quote.purpose not in requirement.purposes,
        )
        how = next((("deterministic", a) for a in offered
                    if _bound(a, requirement, question, usable, proposal.type)
                    and _deterministic(requirement, a, question, proposal, usable)), None)
        tier = requirement_authority(requirement.name)
        if how is None and verifier is not None and requirement.verifiable and tier == BOUNDED_VERIFIER:
            bound = [a for a in offered if _bound(a, requirement, question, usable, proposal.type)
                     and not (requirement.name == "scope_change" and _is_routine_ma(a.quote.text))]
            if bound:
                candidates = {f"p{a.index}": a for a in bound}
                request = _build_verifier_request(requirement, question, candidates, usable)
                report.verifier_calls += 1
                try:
                    answer = verifier.verify(request)
                except Exception as exc:
                    answer = VerifierAnswer("not_stated")
                    status, why = "refused", f"verifier error: {exc}"
                else:
                    status, why = validate_verifier_answer(
                        answer, request, candidates, lambda cand: _bound(cand, requirement, question, usable, proposal.type), strict=strict
                    )
                report.verifier_answers.append({
                    "requirement": requirement.name, "holds": str(getattr(answer, "holds", "invalid")),
                    "passage": str(getattr(answer, "passage_id", "")), "span": str(getattr(answer, "span", ""))[:400],
                    "accepted": status == "accepted", "why": why,
                })
                if status == "accepted":
                    how = ("verified", candidates[answer.passage_id])
                elif status == "contradicted":
                    report.contradictions.append(f"B: {requirement.name}: {why}")
                    report.sufficiency.append(f"B: {requirement.name}: {why}")
                else:
                    report.sufficiency.append(f"B: {requirement.name}: {why}")
        if how is None:
            met_all = False
            labelled = [a for a in offered if a.quote.purpose in requirement.purposes]
            unbound = [a for a in labelled if not _bound(a, requirement, question, usable, proposal.type)]
            report.requirements[requirement.name] = "missing" + (
                " (no passage offered)" if not labelled else
                " (offered passages are not about the line)" if len(unbound) == len(labelled) else "")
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
        # Preserve independent definition evidence for each constituent entity in multi-part MERGED/SPLIT transitions.
        multi_line = question.old if requirement is OLD_DEFINITION else (question.new if requirement is NEW_DEFINITION else None)
        if multi_line is not None and len(multi_line.parts) > 1:
            for part in multi_line.parts:
                pline = Line(parts=(part,), names=part)
                if with_document_aliases(a.source, pline).found_in(a.quote.text):
                    continue
                extra = next(
                    (cand for cand in offered
                     if cand is not a and _bound(cand, requirement, question, usable, proposal.type)
                     and with_document_aliases(cand.source, pline).found_in(cand.quote.text)
                     and defines(cand.quote.text, with_document_aliases(cand.source, pline), measure=_measure_of(question))),
                    None,
                )
                if extra is not None and (purpose, extra.passage) not in quotes:
                    quotes.append((purpose, extra.passage))
    return quotes, met_all


def consistency(proposal: Proposal, question: Question, quotes: list[tuple[str, Passage]], report: Report,
                cutoff: str | None, *, strict: bool = False) -> list[str]:
    """Layer C: what the registry requires of any decision, checked here before a request is built."""
    problems = []
    if proposal.type not in REQUIREMENTS:
        problems.append(f"C: {proposal.type} is not a decided type")
    if question.old_series is not None and question.new_series is not None and question.old_series == question.new_series \
            and proposal.type not in ("SAME", "REDEFINED", "BASIS_CHANGE"):
        problems.append(f"C: {proposal.type} needs two series; the question's old and new series are one")
    have = {purpose for purpose, _ in quotes}
    if proposal.type in ENTITY_CHANGES and not {"old_definition", "new_definition"} <= have:
        problems.append("C: a change records the old and the new definition (definition and basis context)")
    elif proposal.type == "NEW" and "new_definition" not in have:
        problems.append("C: NEW records the new definition")
    elif proposal.type == "DISCONTINUED" and "old_definition" not in have:
        problems.append("C: DISCONTINUED records the old definition")
    raw_days = [question.sources[p.source].disclosed_at for _, p in quotes
                if p.source in question.sources and question.sources[p.source].disclosed_at]
    parsed_days = []
    for raw in raw_days:
        try:
            ts = TimestampValue.parse(raw)
        except ValueError:
            ts = None
        if ts is not None:
            key = (ts.day, ts.instant.timestamp() if ts.instant is not None else -1.0)
            parsed_days.append((key, raw))
    parsed_days.sort(key=lambda item: item[0])
    report.known_from = parsed_days[-1][1] if parsed_days else None
    effective_cutoff = effective_cutoff_of(question, cutoff)
    if effective_cutoff and report.known_from:
        status = disclosure_eligibility(report.known_from, effective_cutoff)
        if status == INELIGIBLE:
            problems.append(f"C: the decision would be known from {report.known_from}, after the cutoff")
        elif strict and status == UNKNOWN:
            problems.append(f"C: known_from {report.known_from!r} vs cutoff "
                            f"{getattr(effective_cutoff, 'raw', effective_cutoff)!r} eligibility is unknown")
    problems.extend(cardinality_and_subject_problems(proposal, question, quotes))
    if question.registry is not None and question.new_series is not None:
        related = getattr(question.registry, "related_measures", None)
        if callable(related):
            report.related_measures = [f"{g}.{k}" for g, k in related(*question.new_series)]
    return problems


def _omitted_conflicts(proposal: Proposal, question: Question, quotes: list[tuple[str, Passage]],
                       cutoff: str | None = None, *, strict: bool = False) -> list[str]:
    """Issuer statements in the question's cutoff-eligible documents against the proposal that it did not cite.
    For continuity proposals, also checks wider change cues and breakdown-wide statements in eligible sources (§8.7)."""
    from .resolver import _change_type, _group_statement, _statements
    allowed = eligible_sources(question, cutoff, strict=strict)
    cited = {passage.text for _, passage in quotes}
    continuity = proposal.type in _CONTINUITY
    subject_kind = _subject_kind_of(question)
    measure = _measure_of(question)
    canonical_metric = _canonical_metric_of(question)
    against: list[str] = []
    for statement in _statements(question, cutoff=cutoff, strict=strict, purpose="conflict"):
        if statement.passage.source not in allowed:
            continue
        if any(statement.passage.text in c or c in statement.passage.text for c in cited):
            continue
        changed = _change_type(statement, measure, subject_kind, canonical_metric)
        if continuity and changed is not None:
            against.append(f"the issuer states a {changed} of the line: {statement.passage.text[:200]}")
        elif not continuity and UNCHANGED in statement.kinds and not statement.changes and statement.old:
            against.append(f"the issuer states the line unchanged: {statement.passage.text[:200]}")
    if continuity:
        explicit_same = proposal.type == "SAME" and any(p in ("relationship", "continuity") and UNCHANGED in kinds_of(q.text) for p, q in quotes)
        grp = _group_statement(question, cutoff=cutoff, strict=strict, purpose="conflict")
        if grp is not None and grp[1].passage.source in allowed and not (explicit_same and grp[0] in ("REDEFINED", "RECLASSIFIED")):
            if not any(grp[1].passage.text in c or c in grp[1].passage.text for c in cited):
                against.append(f"the issuer states a breakdown-wide {grp[0]}: {grp[1].passage.text[:200]}")
        for cue in _changed_conflicts(question, subject_kind, cutoff=cutoff, strict=strict):
            if cue.source in allowed and not any(cue.text in c or c in cue.text for c in cited):
                against.append(f"the issuer states a scope, basis, or measurement change: {cue.text[:200]}")
                break
    return against


def validate_v2(proposal: Proposal, question: Question, verifier: SemanticVerifier | None = None,
                cutoff: str | None = None, strict: bool = True) -> tuple[Resolution, Report]:
    """What the proposal establishes, through the three layers. Without a verifier only deterministic recognition can
    meet a requirement. `cutoff` defaults to the question's. With `strict`, a model decision is accepted only when every
    context check (`CONTEXT_CHECKS`) can be applied; an unknown check is reported, never counted as passed."""
    report = Report()
    cutoff = effective_cutoff_of(question, cutoff)  # type: ignore[assignment]
    report.context = context_of(question, cutoff)
    base = dict(method="model_assisted", missing=list(proposal.missing_evidence), questions=list(proposal.open_questions),
                conflicting=list(proposal.conflicting_evidence), validation_mode="strict" if strict else "legacy")
    if proposal.type == "UNCERTAIN":
        return Resolution(UNRESOLVED, rationale="the proposal abstains", **base), report
    authentic, report.authenticity = authenticate(proposal, question, cutoff, strict=strict)
    report.authentic = [a.index for a in authentic]
    quotes, met = sufficiency(proposal, question, authentic, verifier, report, strict=strict)
    if report.contradictions:
        return Resolution(CONFLICTING, proposed=proposal.type, rationale="proposal refused: conflicting passages about the line",
                          quotes=quotes, **{**base, "conflicting": base["conflicting"] + report.contradictions}), report
    if proposal.type in _CONTINUITY and proposal.conflicting_evidence:
        report.contradictions.append("continuity proposed beside its own conflicting evidence")
        return Resolution(CONFLICTING, proposed=proposal.type, rationale="proposal refused: its own conflicting evidence",
                          quotes=quotes, **base), report
    if (quotes or authentic) and (against := _omitted_conflicts(proposal, question, quotes, cutoff=cutoff, strict=strict)):
        report.contradictions += against
        return Resolution(CONFLICTING, proposed=proposal.type, rationale="proposal refused: conflicting issuer statements",
                          quotes=quotes, **{**base, "conflicting": base["conflicting"] + against}), report
    report.consistency = consistency(proposal, question, quotes, report, cutoff, strict=strict)
    if strict:
        for problem in strict_context_problems(question, cutoff):
            if problem not in report.consistency:
                report.consistency.append(f"C: {problem}")
        if (unknown := [name for name, state in report.context.items() if state == "unknown"]):
            report.consistency.append(f"C: context unknown ({', '.join(unknown)}): its safeguards cannot be applied")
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


__all__ = ["AUTHORITY_TIERS", "BOUNDED_VERIFIER", "DETERMINISTIC_ONLY", "OWNER_ONLY", "STRONGER_EVIDENCE_REQUIRED",
           "REQUIREMENTS", "Requirement", "SemanticVerifier", "VerifierAnswer", "VerifierPassage", "VerifierRequest",
           "Report", "authenticate", "sufficiency", "consistency", "context_of", "CONTEXT_CHECKS", "validate_v2",
           "VALIDATOR_VERSION"]

