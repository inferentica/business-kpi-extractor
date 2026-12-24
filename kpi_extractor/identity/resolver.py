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
from .candidates import NUMBERS_AGREE, NUMBERS_DIFFER, Candidate, Printed
from .continuity import (all_definitions as _all_definitions, also_relationships as _also,
                         build_candidate as _candidate, change_type as _change_type,
                         changed_conflicts as _changed_conflicts, competing_structural_changes as _competing_changes,
                         identical_definitions as _identical_definitions,
                         is_composition_only_continuity as _is_composition_only, precedence_for as _precedence_for,
                         registry_conflict_evidence as _registry_conflicts,
                         statement_applies_to_measure as _statement_applies_to_measure,
                         subject_kind_of as _subject_kind_of, unchanged_applies_to_measure as _unchanged_applies_to_measure)
from .contracts import FiscalWindow, SubjectContext, TemporalContext
from .passages import Passage, SourceText, normalize
from .statements import (BASIS, BEGUN, CORRECTION, ENDED, MEMBERSHIP, MERGE, RENAME, REPLACE, REVISED, SCOPE, SPLIT,
                         UNCHANGED, Line, Statement, core, find_group_statements, find_statements)
from .subjects import DESTINATION, MOVED, SOURCE, parse_moves, sides
from .temporal import eligible_sources, strict_context_problems, target_period_conflict, target_period_of, temporal_problem

DECIDER = f"resolver:{RESOLVER_VERSION}"
ESTABLISHED, DECIDED, PROPOSED, CONFLICTING, UNRESOLVED, HELD = (
    "established", "decided", "proposed", "conflicting", "unresolved", "held")
ENTITY_CHANGES = frozenset({"REDEFINED", "SPLIT", "MERGED", "RECLASSIFIED", "BASIS_CHANGE"})
# A sentence that states the before and the after itself ("previously included in X, now part of Y").
_DELTA = re.compile(r"\bpreviously\b|\bformerly\b|\bprior to\b|\blegacy\b|\badditionally includes?\b|\bno longer includes?\b|"
                    r"\bnow (?:includes?|part of)\b|\bbecame part of\b|\b(?:inclusion|addition) of\b|\bfrom\b.{0,120}\b(?:to|into)\b|\bcombin\w+\b.{0,80}\bwith\b|"
                    r"\b(?:combin\w+|merg\w+)\b.{0,200}\binto\b|\b(?:broken (?:out|down)|divided) into\b", re.I)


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
    # What the question is about (owner ruling 2026-12-05): "metric" (a series' measure), "entity" (a business or activity
    # whose reporting membership may change), or None (a line, as the benchmarks ask: the line moved is RECLASSIFIED).
    subject_kind: str | None = None
    # The decision's historical cutoff (YYYY-MM-DD or precise ISO timestamp): nothing disclosed after it may support a
    # decision (validation v2 / P4-01).
    cutoff: str | None = None
    # Shared Phase 4 contracts (P4-01): optional additive fields preserving existing callers.
    temporal: TemporalContext | None = None
    subject_context: SubjectContext | None = None
    effective_period: FiscalWindow | dict | None = None
    fiscal_year_end: str | None = None
    canonical_metric: str | None = None


@dataclass
class SubjectRelationship:
    """A relationship the issuer states for another subject of the same transition: the business or activity a sentence
    moves (`entity`, RECLASSIFIED from its old line to its new one) and each other line it leaves or joins (`metric`,
    REDEFINED). Each cites its own quotations; the move sentence states where the subject was and where it went."""
    subject: str
    kind: str
    type: str
    from_lines: tuple[str, ...] = ()
    to_lines: tuple[str, ...] = ()
    quotes: list[tuple[str, Passage]] = field(default_factory=list)
    rationale: str = ""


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
    validation_mode: str = "legacy"             # "strict" only under explicit strict=True evaluation (F1)
    # The decided relationship's subject (the question's line: its kind and its part in a stated move), and the
    # relationships the same sentences state for the transition's other subjects.
    subject: dict = field(default_factory=dict)
    subjects: list[SubjectRelationship] = field(default_factory=list)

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


def _statements(question: Question, cutoff: str | None = None, *, strict: bool = False,
                purpose: str = "relationship") -> list[Statement]:
    """Statements of cutoff-eligible documents that print the new figures, or elsewhere naming both lines."""
    sources = eligible_sources(question, cutoff, strict=strict)
    has_target = strict or target_period_of(question) is not None
    found, seen = [], set()
    for key in question.new_sources + tuple(k for k in sources if k not in question.new_sources):
        source = sources.get(key)
        if source is None:
            continue
        for statement in find_statements(source, question.old, question.new):
            if key not in question.new_sources and not statement.names_both and not _footnote_rename(statement, question):
                continue
            if has_target and temporal_problem(statement.passage.text, purpose, question, source,
                                               statement.passage, strict=strict) is not None:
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


_RESPECTIVELY = re.compile(r"\brenam\w*\s+(?:the\s+|our\s+|its\s+)?(?P<a>.+?)\s+(?:(?:reportable\s+)?segments?\s+)?(?:as|to)\s+"
                           r"(?:the\s+)?(?P<b>.+?)\s*(?:(?:reportable\s+)?segments?)?,?\s+respectively\b", re.I)


def _listed(text: str) -> list[str]:
    return [core(p) for p in re.split(r",\s*(?:and\s+)?|\s+and\s+", re.sub(r"\s+(?:reportable\s+)?segments?$", "", text.strip()))
            if p.strip()]


def _respective_rename(statement: Statement, question: Question) -> bool:
    """"renamed A, B and C as X, Y and Z, respectively": a rename of the old line to the new one when they stand at the
    same place of the two lists (compared as whole names, so a generic new name like "Consumer" counts here)."""
    if RENAME not in statement.kinds or not statement.old:
        return False
    match = _RESPECTIVELY.search(normalize(statement.passage.text))
    if match is None:
        return False
    olds, news = _listed(match["a"]), _listed(match["b"])
    return len(olds) == len(news) and any(o in question.old.cores and n in question.new.cores for o, n in zip(olds, news))


def _registry(question: Question, *, strict: bool = False) -> Resolution | None:
    """An established identity from the registry, a cross-measure hold, or None (uses canonical target_period_of; F4)."""
    view, series = question.registry, question.new_series
    if view is None or series is None:
        return None
    if (conflict := target_period_conflict(question)) is not None:
        return Resolution(CONFLICTING, method="registry", conflicting=[conflict],
                          rationale="conflicting target periods prevent registry resolution")
    target_win = target_period_of(question)
    period = target_win.to_dict() if target_win is not None else None
    if period is None and (strict or question.temporal is not None):
        return None
    if (held := cross_measure_hold(view, series, period)) is not None:
        return Resolution(HELD, rationale=held, questions=["decide the measure against its entity's change"])
    links = [l for l in view.links_of(*series, period) if l["status"] == "established"]
    if not links or view.certainty(*series, period) != "resolved":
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


def _definitions(question: Question, keys: tuple[str, ...], line: Line, *, purpose: str = "definition") -> Passage | None:
    found = _all_definitions(question, keys, line, purpose=purpose)
    return found[0] if found else None


def _group_statement(question: Question, cutoff: str | None = None, *, strict: bool = False,
                     purpose: str = "scope") -> tuple[str, Statement] | None:
    """A breakdown-wide change in a cutoff-eligible new document; prioritizes non-exempt structural/basis changes
    (BASIS_CHANGE, SPLIT, MERGED) over generic REDEFINED/RECLASSIFIED intros so a reorg intro never masks BASIS_CHANGE."""
    sources = eligible_sources(question, cutoff, strict=strict)
    has_target, subject_kind = target_period_of(question) is not None, _subject_kind_of(question)
    fallback: tuple[str, Statement] | None = None
    for key in question.new_sources:
        if (source := sources.get(key)) is None:
            continue
        for statement in find_group_statements(source, question.old, question.new):
            if has_target and temporal_problem(statement.passage.text, purpose, question, source,
                                               statement.passage, strict=strict) is not None:
                continue
            if not _statement_applies_to_measure(statement.passage.text, question.measure):
                continue
            if (kind := _change_type(statement, question.measure, subject_kind, question.canonical_metric)) is not None:
                if kind not in ("REDEFINED", "RECLASSIFIED"):
                    return kind, statement
                fallback = fallback or (kind, statement)
    return fallback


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
    """SPLIT or MERGED when the sentence matches exact endpoint shape (1->2+ or 2+->1)."""
    olds, news = question.old.count(statement.old), question.new.count(statement.new)
    if SPLIT in statement.kinds and statement.old and news >= 2 and not (question.new.cores <= question.old.cores):
        return "SPLIT"
    if MERGE in statement.kinds and olds >= 2 and statement.new:
        return "MERGED"
    if REPLACE in statement.kinds and statement.old and statement.new:
        return "SPLIT" if (olds == 1 and news >= 2) else ("MERGED" if (olds >= 2 and news == 1) else None)
    return None


def _subject_type(statement: Statement, question: Question, kind: str | None) -> tuple[str | None, str | None]:
    """The change type of the question's line in a sentence that moves something (owner ruling 2026-12-05)."""
    if kind is None or (kind == "SPLIT" and _structural(statement, question) != "SPLIT"):
        return None, None
    if kind == "BASIS_CHANGE":
        return "BASIS_CHANGE", None
    subject_kind, moves = _subject_kind_of(question), parse_moves(statement.passage.text)
    if subject_kind == "entity" and question.old.cores != question.new.cores and (
        MEMBERSHIP in statement.kinds or any(m.role(question.old) == SOURCE and m.role(question.new) == DESTINATION for m in moves)
    ):
        return "RECLASSIFIED", MOVED
    roles = [r for move in moves if (r := move.role(question.new) or move.role(question.old))]
    if not roles:
        if subject_kind == "entity" and kind == "REDEFINED" and MEMBERSHIP in statement.kinds:
            return "RECLASSIFIED", None
        return ("REDEFINED", None) if (subject_kind == "metric" and kind == "RECLASSIFIED") else (kind, None)
    role = roles[0]
    if role == MOVED:
        return (None, role) if subject_kind == "metric" else ("RECLASSIFIED", role)
    if role in (SOURCE, DESTINATION) and (kind == "RECLASSIFIED" or (subject_kind == "metric" and kind == "REDEFINED")):
        return "REDEFINED", role
    return kind, role


def subject_relationships(statements: list[Statement], question: Question) -> list[SubjectRelationship]:
    """Every move the statements state, as relationships of its subjects: the moved business RECLASSIFIED from the lines
    it left to the lines it joined, and each of those lines REDEFINED (except the question's own line, which is the
    resolution itself). A move whose sentence was not reopened at its place is left out."""
    out, seen = [], set()
    moves = [(statement, move) for statement in statements if statement.passage.reopened
             for move in parse_moves(statement.passage.text)]
    for statement, move in moves:
        olds, news = sides(move)
        quotes = [("relationship", statement.passage), ("old_definition", statement.passage),
                  ("new_definition", statement.passage)]
        key = ("entity", core(move.subject))
        known = [k for k in seen if k[0] == "entity" and (k[1] in key[1] or key[1] in k[1])]
        if not known:
            seen.add(key)
            out.append(SubjectRelationship(move.subject, "entity", "RECLASSIFIED", tuple(olds), tuple(news), list(quotes),
                                           "the issuer states the business moved between reported lines"))
        for name in olds + news:
            if question.old.found_in(name) or question.new.found_in(name) or ("metric", core(name)) in seen:
                continue
            seen.add(("metric", core(name)))
            out.append(SubjectRelationship(name, "metric", "REDEFINED", (name,), (name,), list(quotes),
                                           f"the issuer states a business {'left' if name in olds else 'joined'} the line"))
    return out


def resolve(question: Question, *, strict: bool = False) -> Resolution:
    """The deterministic resolution of one question. Under strict=True (F1), missing/invalid cutoff or missing/conflicting
    target_period fails closed and results carry validation_mode='strict'; legacy mode stays 'legacy'."""
    mode = "strict" if strict else "legacy"
    if strict and (problems := strict_context_problems(question)):
        return Resolution(UNRESOLVED, rationale="strict temporal context required", missing=problems, validation_mode=mode)
    subject_kind = _subject_kind_of(question)
    if (registry := _registry(question, strict=strict)) is not None:
        if registry.outcome == ESTABLISHED and question.sources:
            reasons, c_quotes = _registry_conflicts(question, _statements(question, strict=strict), _group_statement(question), subject_kind)
            if reasons:
                return Resolution(CONFLICTING, proposed=registry.type, metric_id=registry.metric_id, method="registry",
                                  via=registry.via, conflicting=reasons, quotes=c_quotes, validation_mode=mode,
                                  rationale="established registry link is contradicted by eligible current-filing disclosure")
        registry.validation_mode = mode
        return registry
    statements = _statements(question, strict=strict)
    candidate = _candidate(question, statements)
    differ = NUMBERS_DIFFER in candidate.signals
    raw_changes = [(t, s) for s in statements
                   if (t := _change_type(s, question.measure, subject_kind, question.canonical_metric)) is not None]
    renames = [s for s in statements if RENAME in s.kinds and (s.names_both or _footnote_rename(s, question)
                                                                or _respective_rename(s, question))
               and question.old.cores != question.new.cores]
    same_names = question.old.cores == question.new.cores
    all_unchanged = [s for s in statements if UNCHANGED in s.kinds and not s.changes
                     and (s.old or same_names or (bool(renames) and s.new))]
    unchanged = [s for s in all_unchanged
                 if _unchanged_applies_to_measure(s.passage.text, question.measure, question.canonical_metric,
                                                  subject_kind=subject_kind)]
    corrections = [s for s in statements if CORRECTION in s.kinds and REVISED in s.kinds and not s.changes]
    revised = [s for s in statements if REVISED in s.kinds and not s.changes and s not in corrections]
    out = Resolution(UNRESOLVED, candidate=candidate, validation_mode=mode)

    edge = _begun_or_ended(question, statements)
    if edge is not None:
        kind, statement = edge
        out.proposed, out.type, out.quotes = kind, kind, [("relationship", statement.passage)]
        side, keys = (question.new, question.new_sources) if kind == "NEW" else (question.old, question.old_sources)
        def_purpose = "new_definition" if kind == "NEW" else "old_definition"
        definition = _definitions(question, keys or tuple(eligible_sources(question)), side, purpose=def_purpose)
        if definition is not None:
            out.quotes.append(("new_definition" if kind == "NEW" else "old_definition", definition))
        else:
            out.missing.append(f"{'new' if kind == 'NEW' else 'old'}_definition: no sentence defines the line")
        out.rationale = f"the issuer states the line {'begins' if kind == 'NEW' else 'ends'}"
        out.outcome = DECIDED if out.complete else PROPOSED
        out.type = out.type if out.outcome == DECIDED else "UNCERTAIN"
        out.decided_by = DECIDER if out.outcome == DECIDED else None
        return out
    out.subjects = subject_relationships(statements, question)
    roles: dict[int, str] = {}
    typed = []
    for t, statement in raw_changes:
        kind, role = _subject_type(statement, question, t)
        if role is not None:
            roles[id(statement)] = role
        if kind is not None:
            typed.append((kind, statement))
    changes = typed
    # Two differently named lines are one transition only when the issuer links them: a sentence naming both, or the
    # same name. A change stated of one side alone ("RMD became part of Raytheon") is about that line, not about its
    # relation to the other side's line: it is context (the transition's other subjects), never the decision.
    linked = same_names or bool(question.old.cores & question.new.cores) or bool(renames) or \
        any(s.names_both for s in statements)
    unlinked_changes: list[Statement] = []
    unlinked_unchanged: list[Statement] = []
    if not linked:
        unlinked_changes = [s for _, s in changes if not s.names_both]
        changes = [(t, s) for t, s in changes if s.names_both]
        unlinked_unchanged = list(unchanged)
        unchanged = []
        corrections = []
        if unlinked_changes:
            out.questions.append("a change is stated of one line only; nothing links the old and the new line")
    structural = [(t, s) for s in statements if (t := _structural(s, question)) is not None]
    if structural:
        shaped = {id(s) for _, s in structural}
        changes = structural + [(t, s) for t, s in changes if id(s) not in shaped]
    if changes:
        if (competing := _competing_changes(changes)):
            out.outcome = CONFLICTING
            out.proposed = competing[0][0]
            out.conflicting = [f"competing {k}: {s.passage.text[:200]}" for k, s in competing]
            out.also = [{"type": k, "source": s.passage.source, "quote": s.passage.text[:300]} for k, s in competing]
            out.quotes = [("conflict", s.passage) for _, s in competing]
            out.rationale = f"competing structural changes ({', '.join(k for k, _ in competing)}) cannot be silently collapsed"
            return out
        precedence = _precedence_for(subject_kind)
        kind = structural[0][0] if structural else max(
            {t for t, _ in changes}, key=lambda t: (sum(s.names_both for k, s in changes if k == t),
                                                   sum(k == t for k, _ in changes), -precedence.index(t)))
        deciding = sorted((s for t, s in changes if t == kind), key=lambda s: not s.names_both)[:2]
        out.also = _also(kind, statements, renames, question.measure, subject_kind, question.canonical_metric)
        out.proposed = kind
        out.subject = {"kind": subject_kind or "line",
                       "role": next((roles[id(s)] for s in deciding if id(s) in roles), "line")}
        if unchanged:
            out.outcome = CONFLICTING
            out.conflicting = [f"the issuer states the line unchanged: {unchanged[0].passage.text[:200]}"]
            out.quotes = [("relationship", s.passage) for s in deciding] + [("conflict", unchanged[0].passage)]
            out.rationale = f"the issuer states a change ({kind}) and that the line is unchanged"
            return out
        out.quotes = [("relationship", s.passage) for s in deciding]
        old_def = _definitions(question, question.old_sources, question.old, purpose="old_definition")
        new_def = _definitions(question, question.new_sources, question.new, purpose="new_definition")
        # A sentence that states the before and the after defines a side only when it names that side's line.
        delta_old = next((s.passage for s in deciding if _DELTA.search(s.passage.text) and s.passage.reopened
                          and question.old.found_in(s.passage.text)), None)
        delta_new = next((s.passage for s in deciding if _DELTA.search(s.passage.text) and s.passage.reopened
                          and question.new.found_in(s.passage.text)), None)
        old_def, new_def = old_def or delta_old, new_def or delta_new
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

    if unlinked_changes and unlinked_unchanged:
        same_side_conflict = any(
            (u.old and c.old) or (u.new and c.new) for u in unlinked_unchanged for c in unlinked_changes
        )
        if same_side_conflict:
            out.outcome = CONFLICTING
            out.conflicting = [f"the issuer states a change and that the line is unchanged: {unlinked_changes[0].passage.text[:200]}"]
            out.quotes = [("conflict", unlinked_changes[0].passage), ("continuity", unlinked_unchanged[0].passage)]
            out.rationale = "unlinked side statements state both a change and unchanged"
            return out

    # Conflict-first evaluation BEFORE accepting SAME or RENAMED (never nested inside `if not continuity:`):
    group = _group_statement(question)
    changed_cues = _changed_conflicts(question, subject_kind)
    continuity = renames or unchanged or corrections

    if not continuity or (not renames and not same_names):
        if all_unchanged and not unchanged and question.measure:
            if any(_is_composition_only(s.passage.text, question.measure) for s in all_unchanged):
                out.questions.append(
                    "continuity: composition-only statement does not establish unchanged measurement or reporting basis"
                )
            else:
                out.questions.append(
                    f"an unchanged statement applies only to another measure, not {question.measure}"
                )
        if subject_kind == "entity" and any(BASIS in s.kinds for s in statements):
            out.questions.append("a basis change applies to a metric, not an entity")
        out.missing.append("no issuer statement names the line and says how it relates to its predecessor")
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
    continuity_quotes = [("continuity", s.passage) for s in unchanged[:1]
                         if not (renames and s.passage == renames[0].passage)]
    out.quotes = [("relationship", s.passage) for s in (renames or corrections)[:1]] + continuity_quotes

    if group is not None and not (kind == "SAME" and unchanged and group[0] in ("REDEFINED", "RECLASSIFIED")):
        g_kind, g_stmt = group
        out.outcome = CONFLICTING
        out.proposed = g_kind
        out.conflicting = [f"the issuer states a breakdown-wide {g_kind}: {g_stmt.passage.text[:200]}"]
        out.quotes.append(("conflict", g_stmt.passage))
        out.rationale = f"the issuer's {kind.lower()} continuity is contradicted by a breakdown-wide {g_kind}"
        return out
    if revised:
        out.outcome = CONFLICTING
        out.conflicting = [f"the issuer revised the line without stating why: {revised[0].passage.text[:200]}"]
        out.quotes.append(("conflict", revised[0].passage))
        out.rationale = f"the issuer's {kind.lower()} statement is contradicted by an unattributed revision"
        return out
    if changed_cues:
        out.outcome = CONFLICTING
        out.conflicting = [f"the issuer states a scope, basis, or measurement change: {changed_cues[0].text[:200]}"]
        out.quotes.append(("conflict", changed_cues[0]))
        out.rationale = f"the issuer's {kind.lower()} continuity is contradicted by a stated change"
        return out
    if differ and not corrections:
        out.outcome = CONFLICTING
        out.conflicting = ["an overlapping period's figures differ beyond their printed rounding and no statement explains it"]
        out.rationale = f"the issuer's {kind.lower()} statement is contradicted by a restated figure"
        return out

    if kind == "RENAMED":
        rename_unchanged = any(
            UNCHANGED in s.kinds and not s.changes
            and _unchanged_applies_to_measure(s.passage.text, question.measure, question.canonical_metric,
                                              subject_kind=subject_kind)
            for s in renames
        )
        identical_defs = None if (unchanged or rename_unchanged) else _identical_definitions(question)
        if not (unchanged or rename_unchanged or identical_defs):
            out.outcome = PROPOSED
            out.type = "UNCERTAIN"
            out.missing.append(
                "continuity: positive evidence of unchanged scope, definition, measurement, or basis is required to decide RENAMED"
            )
            out.rationale = "the issuer states a rename without positive continuity evidence"
            return out
        if identical_defs is not None:
            od, nd = identical_defs
            out.quotes.extend([("old_definition", od), ("new_definition", nd)])

    out.type = kind
    out.rationale = ("the issuer renames the line with positive continuity evidence and no other change" if renames else
                     "the issuer corrected an error on the unchanged line" if corrections else
                     "the issuer states the line unchanged")
    out.outcome = DECIDED if out.complete else PROPOSED
    if out.outcome == PROPOSED:
        out.type, out.missing = "UNCERTAIN", out.missing + ["a reopened quotation of the statement"]
    out.decided_by = DECIDER if out.outcome == DECIDED else None
    if NUMBERS_AGREE not in candidate.signals and not corrections:
        out.questions.append("no overlapping period was compared")
    return out
