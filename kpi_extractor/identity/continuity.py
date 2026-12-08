"""Measure-aware continuity, definition-equality, and conflict-scan helpers for deterministic resolution (`P4-03`)."""
from __future__ import annotations

import re

from .contracts import CANONICAL_PROFIT_METRICS, MEASURES
from .passages import Passage, normalize
from .statements import (_BLANKET, _BOILERPLATE, _OFF_TOPIC, _ON_TOPIC, _STRUCTURAL, _VARIANCE, BASIS, CORRECTION,
                         MEMBERSHIP, MERGE, SCOPE, SPLIT, UNCHANGED, Line, Statement, core, find_definitions, kinds_of)
from .subjects import MOVED, parse_moves
from .temporal import eligible_sources, target_period_of, temporal_problem

_PRECEDENCE = ("SPLIT", "MERGED", "BASIS_CHANGE", "REDEFINED", "RECLASSIFIED")
_ENTITY_PRECEDENCE = ("SPLIT", "MERGED", "RECLASSIFIED", "REDEFINED", "BASIS_CHANGE")
_MEASURE_PATTERNS = {name: re.compile(pattern, re.I) for name, pattern in MEASURES.items() if pattern}
_GENERAL_CONTINUITY = re.compile(
    r"\b(?:composition|scope|operations?|business(?:es)?|activities|structure|definition|historical|"
    r"financial\s+results|segment\s+(?:results|information)|amounts?|name\s+change\s+only|"
    r"otherwise\s+(?:unchanged|the\s+same)|reporting\s+basis)\b",
    re.I,
)
_CLAUSE_END = re.compile(r"[.;]|,?\s*\b(?:while|whereas|but|however|although|except)\b", re.I)
_CLAUSE_START = re.compile(r"[.;,]|\b(?:while|whereas|but|however|although)\b", re.I)
_UNCHANGED_POST = re.compile(
    r"\bno (?:changes?|impact|effect) (?:to|on|in)\b|"
    r"\b(?:did|does|do|will) not (?:change|impact|affect|alter|modify|have an? (?:impact|effect) on|"
    r"result in (?:any )?(?:changes?|impact|effect) (?:to|on|in))\b|"
    r"\bwithout (?:any )?(?:changes?|alteration) (?:to|in)\b",
    re.I,
)
_UNCHANGED_PRED = re.compile(
    r"\b(?:is|are|was|were|remains?|remained) (?:otherwise )?(?:unchanged|the same)\b|"
    r"\b(?:did|does|do|will) not (?:change|alter)\b",
    re.I,
)
_CHANGED = re.compile(
    r"\b(?:fold(?:ed|ing)?|mov(?:ed|ing)|transferr(?:ed|ing)|combin(?:ed|ing)|merg(?:ed|ing)|split|"
    r"divided|separat(?:ed|ing)|reorganiz\w*|realign\w*|reclassif\w*|recast|now (?:also )?(?:includes?|"
    r"carries|contains|comprises|excludes?)|no longer (?:includes?|reported)|added to|removed from|"
    r"chang(?:e|ed|es|ing)\s+(?:the\s+|our\s+|its\s+)?(?:measure|basis|methodology|definition|scope|allocation))\b",
    re.I,
)
_UNAFFECTED = re.compile(
    r"\b(?:not|no|nor|wasn't|weren't|was not|were not|did not|didn't)\b[^.;]{0,30}?\b(?:affected|impacted|"
    r"changed?|changes|modified|altered)\b|\bunchanged\b|\bunaffected\b|\bremain(?:s|ed)? (?:the same|"
    r"unchanged)\b|\bconsistent with (?:the )?prior\b",
    re.I,
)


def subject_kind_of(question) -> str | None:
    return question.subject_kind or (question.subject_context.subject_kind if question.subject_context else None)


def precedence_for(subject_kind: str | None) -> tuple[str, ...]:
    return _ENTITY_PRECEDENCE if subject_kind == "entity" else _PRECEDENCE


def measure_family(measure: str | None) -> str | None:
    if not measure:
        return None
    if measure in MEASURES:
        return measure
    if measure in CANONICAL_PROFIT_METRICS:
        return "operating_income"
    return measure


def _unchanged_clauses(text: str) -> list[str]:
    clauses = []
    for match in _UNCHANGED_POST.finditer(text):
        end_match = _CLAUSE_END.search(text, match.end())
        clauses.append(text[match.start():end_match.start() if end_match else len(text)])
    for match in _UNCHANGED_PRED.finditer(text):
        start = 0
        for sep in _CLAUSE_START.finditer(text, 0, match.start()):
            start = sep.end()
        clauses.append(text[start:match.end()])
    return clauses or [text]


_CANON_PROFIT_RE = {
    "adjusted_ebitda": re.compile(r"\badjusted\s+ebitda\b", re.I),
    "adjusted_ebita": re.compile(r"\badjusted\s+ebita\b", re.I),
    "ebitda": re.compile(r"(?<!adjusted\s)\bebitda\b", re.I),
    "operating_income": re.compile(r"\b(?:operating\s+(?:income|profit|loss)|segment\s+(?:operating\s+)?(?:income|profit))\b", re.I),
    "adjusted_operating_income": re.compile(r"\badjusted\s+operating\s+(?:income|profit)\b", re.I),
}
_COMPOSITION_ONLY = re.compile(r"\b(?:composition|scope|businesses?|structure|activities|operations?)\b", re.I)


def unchanged_applies_to_measure(text: str, measure: str | None, canonical_metric: str | None = None, *,
                                 for_basis: bool = False) -> bool:
    """Whether an UNCHANGED clause in `text` applies to `measure` (not exclusively to a different measure or
    different canonical profit metric)."""
    family = measure_family(measure)
    canon = (canonical_metric or (measure if measure in CANONICAL_PROFIT_METRICS else None) or "").lower()
    for clause in _unchanged_clauses(text):
        if _GENERAL_CONTINUITY.search(clause):
            if for_basis and _COMPOSITION_ONLY.search(clause) and not re.search(r"\b(?:basis|measurement|results|amounts?|financial)\b", clause, re.I):
                continue
            return True
        named = {name for name, pattern in _MEASURE_PATTERNS.items() if pattern.search(clause)}
        if not named:
            return True
        if family and family in named:
            if family == "operating_income" and canon in _CANON_PROFIT_RE:
                clause_canons = {k for k, pat in _CANON_PROFIT_RE.items() if pat.search(clause)}
                if clause_canons and canon not in clause_canons:
                    continue
            return True
    return False


def statement_applies_to_measure(text: str, measure: str | None) -> bool:
    """Whether a breakdown-wide statement applies to `measure` (when `measure` is known and statement names only another)."""
    family = measure_family(measure)
    if not family:
        return True
    if _GENERAL_CONTINUITY.search(text) or re.search(r"\b(?:segment structure|reportable segments?|segment reporting)\b", text, re.I):
        return True
    named = {name for name, pattern in _MEASURE_PATTERNS.items() if pattern.search(text)}
    if family == "other_kpi":
        return not named
    return not named or family in named


def change_type(statement: Statement, measure: str | None = None, subject_kind: str | None = None,
                canonical_metric: str | None = None) -> str | None:
    kinds = statement.changes
    if subject_kind == "entity":
        kinds = kinds - {BASIS}
    if kinds == {BASIS} and UNCHANGED in statement.kinds and unchanged_applies_to_measure(
            statement.passage.text, measure, canonical_metric, for_basis=True):
        return None
    if SPLIT in kinds and SCOPE not in kinds:
        return "SPLIT"
    if MERGE in kinds and SCOPE not in kinds:
        return "MERGED"
    if BASIS in kinds:
        return "BASIS_CHANGE"
    if subject_kind == "entity" and MEMBERSHIP in kinds:
        return "RECLASSIFIED"
    if SCOPE in kinds:
        return "REDEFINED"
    if MEMBERSHIP in kinds:
        return "RECLASSIFIED"
    return None


def _definition_text(text: str, line: Line) -> str:
    folded = normalize(text).lower()
    for name in sorted(line.names, key=len, reverse=True):
        folded = folded.replace(normalize(name).lower(), "<line>")
    return " ".join(re.sub(r"[^\w<>]+", " ", folded).split())


def all_definitions(question, keys: tuple[str, ...], line: Line, *, purpose: str = "definition") -> list[Passage]:
    sources = eligible_sources(question)
    has_target = target_period_of(question) is not None
    found = []
    for key in keys:
        if (source := sources.get(key)) is not None:
            for passage in find_definitions(source, line):
                if has_target and temporal_problem(passage.text, purpose, question, source, passage,
                                                   require_transition_binding=False) is not None:
                    continue
                if passage.reopened:
                    found.append(passage)
    return found


def identical_definitions(question) -> tuple[Passage, Passage] | None:
    """Old and new definitions from old_sources and new_sources that are verbatim/normalized identical (names aside)."""
    old_defs = all_definitions(question, question.old_sources, question.old, purpose="old_definition")
    new_defs = all_definitions(question, question.new_sources, question.new, purpose="new_definition")
    for od in old_defs:
        norm_old = _definition_text(od.text, question.old)
        if not norm_old:
            continue
        for nd in new_defs:
            if od.source == nd.source and od.locator == nd.locator:
                continue
            if norm_old == _definition_text(nd.text, question.new):
                return od, nd
    return None


def _unaffected_for_line(text: str, names: tuple[str, ...]) -> bool:
    folded = text.lower()
    for match in _UNAFFECTED.finditer(text):
        start = max(folded.rfind(b, 0, match.start()) for b in (",", ";", ":", " and ", " but ", " while ", " whereas "))
        clause = folded[max(start, 0):match.end()]
        if any(n.lower() in clause for n in names if n):
            return True
    return False


def changed_conflicts(question, subject_kind: str | None) -> list[Passage]:
    """Wider scope/basis/measurement change cues naming a line that block accepting SAME or RENAMED."""
    sources = eligible_sources(question)
    has_target = target_period_of(question) is not None
    all_names = tuple(question.old.names) + tuple(question.new.names)
    found: list[Passage] = []
    for key in question.new_sources + tuple(k for k in sources if k not in question.new_sources):
        if (source := sources.get(key)) is None:
            continue
        for block_id, index, sentence in source.sentences():
            on_old, on_new = question.old.found_in(sentence), question.new.found_in(sentence)
            if not (on_old or on_new):
                continue
            if key not in question.new_sources and not (on_old and on_new and {core(n) for n in on_old} != {core(n) for n in on_new}):
                continue
            cleaned = _BLANKET.sub(" ", sentence)
            if _OFF_TOPIC.search(cleaned) and not _ON_TOPIC.search(cleaned):
                continue
            if _BOILERPLATE.search(cleaned) or (_VARIANCE.search(cleaned) and not _STRUCTURAL.search(cleaned)):
                continue
            if has_target and temporal_problem(sentence, "relationship", question, source,
                                               source.sentence_passage(block_id, index, sentence),
                                               require_transition_binding=False) is not None:
                continue
            kinds = kinds_of(cleaned)
            if CORRECTION in kinds or not _CHANGED.search(cleaned):
                continue
            stripped_transfer = re.sub(r"\btransferred\s+to\s+(?:the\s+|our\s+)?customers?\b", " ", cleaned, flags=re.I)
            if not _CHANGED.search(stripped_transfer):
                continue
            if subject_kind == "metric" and any(
                (m.role(question.new) == MOVED or m.role(question.old) == MOVED) for m in parse_moves(cleaned)
            ):
                continue
            if subject_kind == "entity" and BASIS in kinds and not (kinds & {SCOPE, MEMBERSHIP, SPLIT, MERGE}):
                continue
            if _unaffected_for_line(cleaned, all_names):
                continue
            found.append(source.sentence_passage(block_id, index, sentence))
    return found
