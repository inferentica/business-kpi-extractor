"""Deterministic identity resolution: what the evidence establishes about a line's predecessor, from positive evidence
only, with explicit inputs (`Question`) and outputs (`Resolution`).

Decides from:
- the registry: an established link of the series whose active mapping applies to the period, or a live decided SAME or
  RENAMED relationship naming the series (established identity: nothing new is decided);
- the issuer's own statements (`statements`), read in the documents that print the new figures, and elsewhere only when
  a statement names both lines: a change (moved, realigned, now includes: REDEFINED; reclassified: RECLASSIFIED; a basis
  or accounting change: BASIS_CHANGE; split, combined: SPLIT, MERGED) or a rename linking the two names with nothing
  else changed (RENAMED), an explicitly unchanged line (SAME), a corrected error (SAME: a restatement on an unchanged
  identity, whatever its size).

Never decides from labels, tags or numbers. A rename whose overlapping figures differ beyond their printed rounding
with nothing explaining it is conflicting evidence; a change and an explicit "unchanged" together are conflicting too.
Everything else is UNCERTAIN: the reading stays, with its candidates and what is missing.

A decided type carries its quotations: `relationship` (and `continuity` when stated) for SAME/RENAMED; `relationship`,
`old_definition` and `new_definition` for a change. When a change's definitions are not quoted the type is still
reported (`proposed`) but not decided (`Resolution.complete` is False)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..registry.requests import RESOLVER_VERSION
from ..registry.view import CONTINUOUS, RegistryView, covers, period_rank
from .candidates import (COMPARATIVE, ISSUER_REFERENCE, NUMBERS_AGREE, NUMBERS_DIFFER, Candidate, Printed,
                         label_signals, number_signals)
from .passages import Passage, SourceText, normalize
from .statements import (BASIS, BEGUN, CORRECTION, ENDED, MEMBERSHIP, MERGE, RENAME, REVISED, SCOPE, SPLIT, UNCHANGED,
                         Line, Statement, core, find_definitions, find_group_statements, find_statements)

DECIDER = f"resolver:{RESOLVER_VERSION}"
ESTABLISHED, DECIDED, PROPOSED, CONFLICTING, UNRESOLVED, HELD = (
    "established", "decided", "proposed", "conflicting", "unresolved", "held")
ENTITY_CHANGES = frozenset({"REDEFINED", "SPLIT", "MERGED", "RECLASSIFIED", "BASIS_CHANGE"})
# A sentence that states the before and the after itself ("previously included in X, now part of Y").
_DELTA = re.compile(r"\bpreviously\b|\bformerly\b|\bprior to\b|\badditionally includes?\b|\bno longer includes?\b|"
                    r"\bnow (?:includes?|part of)\b|\bbecame part of\b|\b(?:inclusion|addition) of\b|\bfrom\b.{0,120}\b(?:to|into)\b|\bcombin\w+\b.{0,80}\bwith\b|"
                    r"\b(?:combin\w+|merg\w+)\b.{0,200}\binto\b|\bbroken (?:out|down) into\b", re.I)
_PRECEDENCE = ("SPLIT", "MERGED", "BASIS_CHANGE", "REDEFINED", "RECLASSIFIED")


@dataclass(frozen=True)
class Overlap:
    """One period printed on both sides: (old printing, new printing), and where each was printed."""
    period: str
    old: Printed
    new: Printed
    old_source: str
    new_source: str
    old_row: str = ""
    new_row: str = ""


@dataclass
class Question:
    """What identity resolution reads: the two sides' names, their overlapping printings, the source documents (keyed),
    which documents print the new and the old figures, the registry and the series when known."""
    company_id: str
    old: Line
    new: Line
    overlaps: list[Overlap] = field(default_factory=list)
    sources: dict[str, SourceText] = field(default_factory=dict)
    new_sources: tuple[str, ...] = ()
    old_sources: tuple[str, ...] = ()
    registry: RegistryView | None = None
    old_series: tuple[str, str] | None = None
    new_series: tuple[str, str] | None = None
    period: dict | None = None
    measure: str | None = None         # the series' measure (revenue, operating_income, ...) when known


@dataclass
class Resolution:
    outcome: str                       # established | decided | proposed | conflicting | unresolved | held
    type: str = "UNCERTAIN"            # the decided type (UNCERTAIN unless decided or established)
    proposed: str | None = None        # the type the issuer's statements point to, decided or not
    decided_by: str | None = None
    method: str = "deterministic"
    quotes: list[tuple[str, Passage]] = field(default_factory=list)   # (purpose, passage)
    rationale: str = ""
    conflicting: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    candidate: Candidate | None = None
    metric_id: str | None = None
    via: dict = field(default_factory=dict)     # established: the mapping or relationship that carries it
    # Other relationships the issuer states at the same time (a rename beside a scope change, a reclassification beside
    # a redefinition): context recorded with the decision, never a second forced label.
    also: list[dict] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        """Every quotation the decided type needs is reopened at its place (the backend's rule, checked here first)."""
        purposes = {purpose for purpose, passage in self.quotes if passage.reopened}
        if self.type == "UNCERTAIN" or self.outcome == ESTABLISHED:
            return True
        if not purposes & {"relationship", "continuity"}:
            return False
        if self.type == "NEW":            # no predecessor: the new line's definition is all there is to quote
            return "new_definition" in purposes
        if self.type == "DISCONTINUED":   # no successor: the old line's definition
            return "old_definition" in purposes
        return self.type in CONTINUOUS or {"old_definition", "new_definition"} <= purposes


def _change_type(statement: Statement) -> str | None:
    kinds = statement.changes
    if kinds == {BASIS} and UNCHANGED in statement.kinds:
        return None        # an accounting or methodology change the issuer says did not affect the line
    if SPLIT in kinds and SCOPE not in kinds:
        return "SPLIT"
    if MERGE in kinds and SCOPE not in kinds:
        return "MERGED"
    if BASIS in kinds:
        return "BASIS_CHANGE"
    if SCOPE in kinds:
        return "REDEFINED"
    if MEMBERSHIP in kinds:
        return "RECLASSIFIED"
    return None


def _statements(question: Question) -> list[Statement]:
    """Statements of the documents that print the new figures, then elsewhere those that name both lines (or a
    "formerly" footnote in a document whose table prints the new line)."""
    found, seen = [], set()
    for key in question.new_sources + tuple(k for k in question.sources if k not in question.new_sources):
        source = question.sources.get(key)
        if source is None:
            continue
        for statement in find_statements(source, question.old, question.new):
            if key not in question.new_sources and not statement.names_both and not _footnote_rename(statement, question):
                continue
            identity = (normalize(statement.passage.text), statement.kinds)
            if identity not in seen:
                seen.add(identity)
                found.append(statement)
    return found


def _footnote_rename(statement: Statement, question: Question) -> bool:
    """"(1) Formerly "X."": a rename naming the old line only, in a document that prints the new line's figures and no
    longer prints the old name as a row of its own."""
    if RENAME not in statement.kinds or statement.new or not statement.old or question.old.cores == question.new.cores:
        return False
    if not re.search(r"\bformerly\b", statement.passage.text, re.I):
        return False
    source = question.sources[statement.passage.source]
    rows = {normalize(label) for _, _, label, _ in source.rows()}
    return any(question.new.found_in(label) for label in rows) and not any(
        core(label) in question.old.cores and core(label) not in question.new.cores for label in rows)


def _registry(question: Question) -> Resolution | None:
    """An established identity from the registry, a cross-measure hold, or None."""
    view, series = question.registry, question.new_series
    if view is None or series is None:
        return None
    period = question.period
    if (held := cross_measure_hold(view, series, period)) is not None:
        return Resolution(HELD, rationale=held, questions=["decide the measure against its entity's change"])
    links = [l for l in view.links_of(*series, period) if l["status"] == "established"]
    if not links or view.certainty(*series) != "resolved":
        return None
    link = links[0]
    for mapping in view.active_mappings(*series):
        if period is not None and view.mapping_applies(mapping, period) is None:
            return Resolution(ESTABLISHED, "SAME", metric_id=link["metric_id"], method="registry",
                              rationale="an active mapping of the series applies to the period",
                              via={"mapping_id": mapping["mapping_id"]})
    for relationship in view.relationships_of(*series):
        if relationship["type"] in CONTINUOUS and relationship.get("decided_by") != "legacy" \
                and (period is None or covers(relationship.get("effective_from"), relationship.get("effective_to"), period)):
            return Resolution(ESTABLISHED, relationship["type"], metric_id=link["metric_id"], method="registry",
                              rationale="a live decided relationship carries the series",
                              via={"relationship_id": relationship["relationship_id"]})
    return None


def cross_measure_hold(view: RegistryView, series: tuple[str, str], period: dict | None) -> str | None:
    """Why the series' measure cannot continue unchanged: its entity changed (a live entity-level relationship covering
    the period names the entity of the series' metric). Every measure of that entity is under review together."""
    metric_id = view.metric_of(*series, period)
    entity_id = (view.metric(metric_id) or {}).get("entity_id") if metric_id else None
    if not entity_id:
        return None
    rank = period_rank(period)
    for relationship in view.relationships:
        if relationship["type"] not in ENTITY_CHANGES:
            continue
        if entity_id not in (relationship.get("from_entities") or []) + (relationship.get("to_entities") or []):
            continue
        start = period_rank(relationship.get("effective_from"))
        if rank is None or start is None or start <= rank:
            under = sorted({f"{g}.{k}" for m in view.measures_of_entity(entity_id) for g, k in view.series_of_metric(m["metric_id"])})
            return (f"cross_measure: the entity {entity_id} changed ({relationship['type']} {relationship['relationship_id']}); "
                    f"every measure of it is under review: {', '.join(under)}")
    return None


def measures_under_review(view: RegistryView, entity_ids: list[str]) -> list[tuple[str, str]]:
    """The series of every metric of the changed entities: none continues as SAME or RENAMED across the change."""
    return sorted({series for entity in entity_ids for metric in view.measures_of_entity(entity)
                   for series in view.series_of_metric(metric["metric_id"])})


def _candidate(question: Question, statements: list[Statement]) -> Candidate:
    candidate = Candidate(" / ".join(question.old.names) or "?")
    for old in question.old.names:
        for new in question.new.names:
            for signal in label_signals(old, new):
                candidate.add(signal, old=old, new=new)
    for overlap in question.overlaps:
        if overlap.new_source in question.sources and overlap.new_row:
            candidate.add(COMPARATIVE, source=overlap.new_source, row=overlap.new_row, period=overlap.period)
    number_signals(candidate, [(o.old, o.new, o.period) for o in question.overlaps])
    for statement in statements:
        if statement.names_both:
            candidate.add(ISSUER_REFERENCE, source=statement.passage.source, kinds=sorted(statement.kinds))
    return candidate


def _definitions(question: Question, keys: tuple[str, ...], line: Line) -> Passage | None:
    for key in keys:
        if (source := question.sources.get(key)) is not None:
            for passage in find_definitions(source, line):
                if passage.reopened:
                    return passage
    return None


def _group_statement(question: Question) -> tuple[str, Statement] | None:
    """A breakdown-wide change stated in a document that prints the new figures (proposed only, never decided)."""
    for key in question.new_sources:
        if (source := question.sources.get(key)) is not None:
            for statement in find_group_statements(source, question.old, question.new):
                if (kind := _change_type(statement)) is not None:
                    return kind, statement
    return None


def _begun_or_ended(question: Question, statements: list[Statement]) -> tuple[str, Statement] | None:
    """NEW when there is no predecessor and the issuer says it began reporting the line; DISCONTINUED when there is no
    successor and the issuer says it no longer reports it (or moved it to discontinued operations)."""
    if not question.old.names:
        found = next((s for s in statements if BEGUN in s.kinds and s.new), None)
        return ("NEW", found) if found else None
    if not question.new.names:
        found = next((s for s in statements if ENDED in s.kinds and s.old), None)
        return ("DISCONTINUED", found) if found else None
    return None


def _structural(statement: Statement, question: Question) -> str | None:
    """SPLIT or MERGED when the sentence itself has the shape: one line into several named successors (or a successor that
    did not exist before set apart), several named predecessors into one. The shape decides over the wording of the
    move ("realigned", "reclassified") that usually accompanies it."""
    if SPLIT in statement.kinds and (len({core(n) for n in statement.new}) >= 2 or any(
            core(n) not in question.old.cores for n in statement.new) and question.old.names and statement.new):
        return "SPLIT"
    if MERGE in statement.kinds and len({core(n) for n in statement.old}) >= 2 and statement.new:
        return "MERGED"
    return None


def _also(kind: str, statements: list[Statement], renames: list[Statement]) -> list[dict]:
    """Every other relationship the issuer states beside the decided one, with the sentence that states it."""
    out, seen = [], {kind}
    for statement in statements:
        for other in filter(None, (_change_type(statement), "RENAMED" if statement in renames else None)):
            if other not in seen:
                seen.add(other)
                out.append({"type": other, "source": statement.passage.source, "quote": statement.passage.text[:300]})
    return out


def resolve(question: Question) -> Resolution:
    """The deterministic resolution of one question."""
    if (registry := _registry(question)) is not None:
        return registry
    statements = _statements(question)
    candidate = _candidate(question, statements)
    differ = NUMBERS_DIFFER in candidate.signals
    changes = [(t, s) for s in statements if (t := _change_type(s)) is not None]
    renames = [s for s in statements if RENAME in s.kinds and (s.names_both or _footnote_rename(s, question))
               and question.old.cores != question.new.cores]
    same_names = question.old.cores == question.new.cores
    # "X is unchanged" links X to its own past: it continues the old line only when it names it (or the names are one).
    unchanged = [s for s in statements if UNCHANGED in s.kinds and not s.changes and (s.old or same_names)]
    corrections = [s for s in statements if CORRECTION in s.kinds and REVISED in s.kinds and not s.changes]
    revised = [s for s in statements if REVISED in s.kinds and not s.changes and s not in corrections]
    out = Resolution(UNRESOLVED, candidate=candidate)

    edge = _begun_or_ended(question, statements)
    if edge is not None:
        kind, statement = edge
        out.proposed, out.type, out.quotes = kind, kind, [("relationship", statement.passage)]
        side, keys = (question.new, question.new_sources) if kind == "NEW" else (question.old, question.old_sources)
        definition = _definitions(question, keys or tuple(question.sources), side)
        if definition is not None:
            out.quotes.append(("new_definition" if kind == "NEW" else "old_definition", definition))
        else:
            out.missing.append(f"{'new' if kind == 'NEW' else 'old'}_definition: no sentence defines the line")
        out.rationale = f"the issuer states the line {'begins' if kind == 'NEW' else 'ends'}"
        out.outcome = DECIDED if out.complete else PROPOSED
        out.type = out.type if out.outcome == DECIDED else "UNCERTAIN"
        out.decided_by = DECIDER if out.outcome == DECIDED else None
        return out
    structural = [(t, s) for s in statements if (t := _structural(s, question)) is not None]
    if structural:
        shaped = {id(s) for _, s in structural}
        changes = structural + [(t, s) for t, s in changes if id(s) not in shaped]
    if changes:
        # A structural split or merge first; else the type most statements state, those naming both lines first; a tie
        # goes to the more specific change.
        kind = structural[0][0] if structural else max(
            {t for t, _ in changes}, key=lambda t: (sum(s.names_both for k, s in changes if k == t),
                                                   sum(k == t for k, _ in changes), -_PRECEDENCE.index(t)))
        deciding = sorted((s for t, s in changes if t == kind), key=lambda s: not s.names_both)[:2]
        out.also = _also(kind, statements, renames)
        out.proposed = kind
        if unchanged:
            out.outcome = CONFLICTING
            out.conflicting = [f"the issuer states the line unchanged: {unchanged[0].passage.text[:200]}"]
            out.quotes = [("relationship", s.passage) for s in deciding] + [("conflict", unchanged[0].passage)]
            out.rationale = f"the issuer states a change ({kind}) and that the line is unchanged"
            return out
        out.quotes = [("relationship", s.passage) for s in deciding]
        old_def = _definitions(question, question.old_sources, question.old)
        new_def = _definitions(question, question.new_sources, question.new)
        delta = next((s.passage for s in deciding if _DELTA.search(s.passage.text) and s.passage.reopened), None)
        old_def, new_def = old_def or delta, new_def or delta
        if old_def is not None:
            out.quotes.append(("old_definition", old_def))
        else:
            out.missing.append("old_definition: no sentence of the earlier documents defines the old line")
        if new_def is not None:
            out.quotes.append(("new_definition", new_def))
        else:
            out.missing.append("new_definition: no sentence of the later documents defines the new line")
        out.type = kind
        out.rationale = f"the issuer states a {kind.lower().replace('_', ' ')} of the line"
        out.outcome = DECIDED if out.complete else PROPOSED
        if out.outcome == PROPOSED:
            out.type = "UNCERTAIN"
        out.decided_by = DECIDER if out.outcome == DECIDED else None
        return out

    continuity = renames or unchanged or corrections
    if not continuity:
        out.missing.append("no issuer statement names the line and says how it relates to its predecessor")
        group = _group_statement(question)
        if group is not None:
            kind, statement = group
            out.proposed = kind
            out.quotes = [("scope", statement.passage)]
            out.questions.append(f"the issuer states a {kind} of the whole breakdown; the line's membership in it is not "
                                 "established")
        if revised:
            out.conflicting.append(f"the issuer revised the line without stating why: {revised[0].passage.text[:200]}")
            out.quotes = [("conflict", revised[0].passage)]
            out.outcome = CONFLICTING
        out.rationale = "no positive evidence of continuity or change"
        return out
    kind = "RENAMED" if renames else "SAME"
    out.proposed = kind
    out.quotes = [("relationship", s.passage) for s in (renames or corrections)[:1]] + \
                 [("continuity", s.passage) for s in unchanged[:1]]
    if differ and not corrections:
        out.outcome = CONFLICTING
        out.conflicting = ["an overlapping period's figures differ beyond their printed rounding and no statement explains it"]
        out.rationale = f"the issuer's {kind.lower()} statement is contradicted by a restated figure"
        return out
    out.type = kind
    out.rationale = ("the issuer renames the line and states no other change" if renames else
                     "the issuer corrected an error on the unchanged line" if corrections else
                     "the issuer states the line unchanged")
    out.outcome = DECIDED if out.complete else PROPOSED
    if out.outcome == PROPOSED:
        out.type, out.missing = "UNCERTAIN", out.missing + ["a reopened quotation of the statement"]
    out.decided_by = DECIDER if out.outcome == DECIDED else None
    if NUMBERS_AGREE not in candidate.signals and not corrections:
        out.questions.append("no overlapping period was compared")
    return out
