"""Model-assisted identity proposals, offline: a provider-independent structured proposal, the bounded context a model
would be given, and the validator that decides what (if anything) a proposal establishes.

No model is called here and none is configured: a proposal arrives as JSON (a recorded response, or a SYNTHETIC one in
tests, labelled by `provenance`). The validator trusts nothing in it:
- the structure must parse (`parse_proposal`); a proposal that supplies financial figures is refused (code reads numbers);
- every quotation must be found verbatim in a document of the question, at its location when one is given (reopened);
- every quotation must be relevant: it names the old or the new line, and a `relationship` quotation states the kind of
  change the proposed type is (a rename for RENAMED, a move or "now includes" for REDEFINED, ...); a definition
  quotation names its side's line and says what it includes;
- a quotation that states a different kind of change contradicts the proposal; continuity proposed beside the model's
  own conflicting evidence is refused;
- confidence, agreement between models, keywords and matching figures are never support: without a relevant reopened
  quotation the proposal establishes nothing.
A validated proposal decides as `model:<proposal_id>` with method `model_assisted`; a change type also needs its old
and new definitions quoted, or it stays proposed (UNCERTAIN)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from ..registry.view import TYPES
from .passages import Passage, SourceText, find_verbatim, reopen
from .resolver import CONFLICTING, DECIDED, PROPOSED, UNRESOLVED, Question, Resolution
from .statements import (BASIS, BEGUN, CORRECTION, ENDED, MEMBERSHIP, MERGE, RENAME, SCOPE, SPLIT, UNCHANGED, defines,
                         find_definitions, find_statements, kinds_of)

PROVENANCES = ("synthetic", "recorded")
PURPOSES = ("relationship", "continuity", "old_definition", "new_definition", "scope", "basis", "entity", "conflict",
            "definition")
# The kinds of statement that support each type's relationship quotation.
SUPPORTS = {"SAME": {UNCHANGED, CORRECTION}, "RENAMED": {RENAME}, "REDEFINED": {SCOPE}, "RECLASSIFIED": {MEMBERSHIP, SCOPE},
            "BASIS_CHANGE": {BASIS}, "SPLIT": {SPLIT}, "MERGED": {MERGE}, "NEW": {BEGUN}, "DISCONTINUED": {ENDED}}
_CHANGE_KINDS = {SCOPE, MEMBERSHIP, BASIS, SPLIT, MERGE}
_FIGURE_KEYS = {"value", "values", "figure", "figures", "amount", "amounts", "number", "numbers"}
_NUMBER_REASON = re.compile(r"\b(?:values?|figures?|numbers?|amounts?)\b.{0,30}\b(?:match|agree|equal|identical|same)\b|"
                            r"\b(?:match|agree)\w*\b.{0,30}\b(?:values?|figures?|numbers?|amounts?)\b", re.I)


class ProposalError(ValueError):
    """The proposal is malformed: it is refused before any check of its content."""


@dataclass(frozen=True)
class ProposedQuote:
    document: str
    text: str
    purpose: str
    locator: dict = field(default_factory=dict)
    supports: str = ""


@dataclass(frozen=True)
class Proposal:
    proposal_id: str
    provenance: str
    type: str
    old_definition: str = ""
    new_definition: str = ""
    scope_change: str = ""
    measurement_change: str = ""
    basis_change: str = ""
    documents: tuple[str, ...] = ()
    quotations: tuple[ProposedQuote, ...] = ()
    explanation: str = ""
    conflicting_evidence: tuple[str, ...] = ()
    missing_evidence: tuple[str, ...] = ()
    open_questions: tuple[str, ...] = ()


def parse_proposal(raw: str | dict) -> Proposal:
    """A proposal from a model's JSON answer; anything malformed raises ProposalError."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (TypeError, ValueError) as error:
        raise ProposalError(f"not JSON: {error}") from error
    if not isinstance(data, dict):
        raise ProposalError("a proposal is a JSON object")
    if _FIGURE_KEYS & set(data) or any(_FIGURE_KEYS & set(q) for q in data.get("quotations") or [] if isinstance(q, dict)):
        raise ProposalError("a proposal never supplies financial figures: code reads every number")
    for name in ("proposal_id", "provenance", "type"):
        if not isinstance(data.get(name), str) or not data[name].strip():
            raise ProposalError(f"{name} is required")
    if data["provenance"] not in PROVENANCES:
        raise ProposalError(f"provenance is {' or '.join(PROVENANCES)}: a response is labelled synthetic or recorded")
    if data["type"] not in TYPES:
        raise ProposalError(f"type {data['type']!r} is no relationship type")
    quotes = data.get("quotations") or []
    if not isinstance(quotes, list):
        raise ProposalError("quotations is a list")
    parsed = []
    for quote in quotes:
        if not isinstance(quote, dict) or not isinstance(quote.get("text"), str) or not isinstance(quote.get("document"), str):
            raise ProposalError("each quotation names its document and its text")
        if quote.get("purpose") not in PURPOSES:
            raise ProposalError(f"quotation purpose {quote.get('purpose')!r} is unknown")
        parsed.append(ProposedQuote(quote["document"], quote["text"], quote["purpose"], dict(quote.get("locator") or {}),
                                    str(quote.get("supports") or "")))
    listed = lambda name: tuple(str(x) for x in data.get(name) or [])  # noqa: E731
    return Proposal(data["proposal_id"], data["provenance"], data["type"], str(data.get("old_definition") or ""),
                    str(data.get("new_definition") or ""), str(data.get("scope_change") or ""),
                    str(data.get("measurement_change") or ""), str(data.get("basis_change") or ""), listed("documents"),
                    tuple(parsed), str(data.get("explanation") or ""), listed("conflicting_evidence"),
                    listed("missing_evidence"), listed("open_questions"))


def proposal_context(question: Question, limit: int = 6000) -> list[dict]:
    """The bounded context a model would read: the sentences that name either line (statements and definitions) with
    their documents and locations, never whole filings. Figures are not part of it."""
    out, size = [], 0
    for key, source in question.sources.items():
        passages = [s.passage for s in find_statements(source, question.old, question.new)]
        passages += find_definitions(source, question.old) + find_definitions(source, question.new)
        for passage in passages:
            if size + len(passage.text) > limit:
                return out
            out.append({"document": key, "locator": passage.locator, "text": passage.text})
            size += len(passage.text)
    return out


def _locate(quote: ProposedQuote, source: SourceText) -> Passage | None:
    """The quotation reopened at its location (given, or the one block that holds it verbatim)."""
    if quote.locator:
        locator = {k: quote.locator[k] for k in ("block_id", "block_index", "block_sha256") if k in quote.locator}
        return Passage(source.key, "text", locator, quote.text, True) if reopen(source, locator, quote.text, "text") else None
    places = find_verbatim(source, quote.text)
    return Passage(source.key, "text", places[0], quote.text, True) if len(places) == 1 else None


def validate(proposal: Proposal, question: Question) -> tuple[Resolution, list[str]]:
    """What the proposal establishes for the question, and every reason a part of it was refused."""
    refused: list[str] = []
    base = dict(method="model_assisted", missing=list(proposal.missing_evidence), questions=list(proposal.open_questions),
                conflicting=list(proposal.conflicting_evidence))
    if proposal.type == "UNCERTAIN":
        return Resolution(UNRESOLVED, rationale="the proposal abstains", **base), refused
    quotes: list[tuple[str, Passage]] = []
    for quote in proposal.quotations:
        source = question.sources.get(quote.document)
        if source is None:
            refused.append(f"{quote.purpose}: cites a document outside the question ({quote.document})")
            continue
        passage = _locate(quote, source)
        if passage is None:
            refused.append(f"{quote.purpose}: not found verbatim at its location in {quote.document}")
            continue
        names_old, names_new = question.old.found_in(quote.text), question.new.found_in(quote.text)
        kinds = kinds_of(quote.text)
        if not (names_old or names_new):
            refused.append(f"{quote.purpose}: names neither line (a keyword alone is no evidence)")
            continue
        if quote.purpose == "relationship":
            if proposal.type in ("SAME", "RENAMED") and kinds & _CHANGE_KINDS:
                refused.append(f"relationship: states a change ({', '.join(sorted(kinds & _CHANGE_KINDS))}), "
                               f"which contradicts {proposal.type}")
                continue
            if not kinds & SUPPORTS[proposal.type]:
                refused.append(f"relationship: states no {proposal.type} ({', '.join(sorted(kinds)) or 'no change'})")
                continue
        if quote.purpose in ("old_definition", "new_definition"):
            side = names_old if quote.purpose == "old_definition" else names_new
            line = question.old if quote.purpose == "old_definition" else question.new
            if not side or not (defines(quote.text, line) or kinds & SUPPORTS.get(proposal.type, set())):
                refused.append(f"{quote.purpose}: does not define the {quote.purpose.split('_')[0]} line")
                continue
        quotes.append((quote.purpose, passage))
    purposes = {purpose for purpose, _ in quotes}
    if not purposes & {"relationship", "continuity"}:
        why = "no relevant quotation found verbatim supports the proposed relationship"
        if _NUMBER_REASON.search(proposal.explanation):
            why += "; matching figures never establish identity"
        return Resolution(UNRESOLVED, proposed=proposal.type, rationale=f"proposal refused: {why}",
                          quotes=quotes, **base), refused + [why]
    if proposal.type in ("SAME", "RENAMED") and proposal.conflicting_evidence:
        why = "continuity proposed beside its own conflicting evidence"
        return Resolution(CONFLICTING, proposed=proposal.type, rationale=f"proposal refused: {why}", quotes=quotes,
                          **base), refused + [why]
    out = Resolution(DECIDED, proposal.type, proposed=proposal.type, decided_by=f"model:{proposal.proposal_id}",
                     quotes=quotes, rationale=proposal.explanation[:1000], **base)
    if not out.complete:
        out.outcome, out.type, out.decided_by = PROPOSED, "UNCERTAIN", None
        out.missing.append("the old and the new definition, quoted and relevant")
    return out, refused
