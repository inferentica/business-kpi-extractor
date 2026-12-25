"""Measure-aware continuity, definition-equality, and conflict-scan helpers for deterministic resolution (`P4-03`)."""
from __future__ import annotations

import re

from .contracts import CANONICAL_PROFIT_METRICS, MEASURES
from .passages import Passage, normalize
from .statements import (_BLANKET, _BOILERPLATE, _STRUCTURAL, _VARIANCE, BASIS, CORRECTION, MEMBERSHIP, MERGE,
                         SCOPE, SPLIT, UNCHANGED, Line, Statement, core, find_definitions, is_off_topic, kinds_of,
                         with_document_aliases)
from .subjects import MOVED, parse_moves
from .temporal import eligible_sources, target_period_of, temporal_problem

_PRECEDENCE = ("SPLIT", "MERGED", "BASIS_CHANGE", "REDEFINED", "RECLASSIFIED")
_ENTITY_PRECEDENCE = ("SPLIT", "MERGED", "RECLASSIFIED", "REDEFINED", "BASIS_CHANGE")
_MEASURE_PATTERNS = {name: re.compile(pattern, re.I) for name, pattern in MEASURES.items() if pattern}
_GENERAL_CONTINUITY = re.compile(
    r"\b(?:composition|constituents?|scope|operations?|business(?:es)?|activities|structure|definition|historical|"
    r"financial\s+results|segment\s+(?:results|information)|amounts?|name\s+change\s+only|"
    r"otherwise\s+(?:unchanged|the\s+same)|reporting\s+basis)\b",
    re.I,
)
_CLAUSE_END = re.compile(r"[.;]|,?\s*\b(?:while|whereas|but|however|although|except)\b", re.I)
_CLAUSE_START = re.compile(r"[.;,]|\b(?:while|whereas|but|however|although)\b", re.I)
_UNCHANGED_POST = re.compile(
    r"\bno (?:changes?|impact|effect) (?:to|on|in)\b|"
    r"\b(?:did|does|do|will) not (?:change|impact|affect|alter|modify|have an? (?:impact|effect) on|"
    r"(?:result in|represent) (?:any )?(?:changes?|impact|effect) (?:to|on|in))\b|"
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
# Multi-dimensional economic continuity taxonomy (P4-04 §8.6):
# Distinguishes entity/operational continuity from metric definition, measurement/allocation, reporting-basis,
# and historical financial-result continuity without relying on a single literal phrase.
_ENTITY_OPERATIONAL_DIM = re.compile(
    r"\b(?:composition|constituents?|segment\s+structure|structure|scope|operations?|activities|business(?:es)?)\b",
    re.I,
)
_METRIC_DEFINITION_DIM = re.compile(
    r"\b(?:definition|defined|measurement|methodolog\w*|calculat\w*|formula|allocation|allocating|measure)\b",
    re.I,
)
_REPORTING_BASIS_DIM = re.compile(
    r"\b(?:reporting\s+basis|accounting\s+basis|basis\s+of\s+presentation|presentation\s+basis|gross|net\s+of)\b",
    re.I,
)
_FINANCIAL_RESULTS_DIM = re.compile(
    r"\b(?:historical|financial\s+results|segment\s+(?:results|information)|amounts?|name\s+change\s+only|"
    r"otherwise\s+(?:unchanged|the\s+same)|consolidated|financial\s+statements?)\b",
    re.I,
)


def continuity_dimensions(clause: str, measure: str | None = None) -> set[str]:
    """Classify which economic continuity dimensions an UNCHANGED clause actually establishes (P4-04 §8.6)."""
    dims: set[str] = set()
    if _ENTITY_OPERATIONAL_DIM.search(clause):
        dims.add("entity_operational")
    if _METRIC_DEFINITION_DIM.search(clause):
        dims.add("metric_definition")
    if _REPORTING_BASIS_DIM.search(clause):
        dims.add("reporting_basis")
    if _FINANCIAL_RESULTS_DIM.search(clause):
        dims.add("financial_results")
    family = measure_family(measure)
    if family and family in {name for name, pat in _MEASURE_PATTERNS.items() if pat.search(clause)}:
        dims.add("target_measure")
    return dims


def is_composition_only_continuity(text: str, measure: str | None) -> bool:
    """True when an UNCHANGED clause asserts only entity composition/scope/operational continuity without
    addressing metric definition, measurement/allocation, reporting basis, historical financial results, or the measure."""
    for clause in _unchanged_clauses(text):
        dims = continuity_dimensions(clause, measure)
        if dims == {"entity_operational"}:
            return True
    return False


def unchanged_applies_to_measure(text: str, measure: str | None, canonical_metric: str | None = None, *,
                                 for_basis: bool = False, subject_kind: str | None = None) -> bool:
    """Whether an UNCHANGED clause in `text` applies to `measure` (not exclusively to a different measure or
    different canonical profit metric, and not entity/operational-only for a metric question)."""
    family = measure_family(measure)
    canon = (canonical_metric or (measure if measure in CANONICAL_PROFIT_METRICS else None) or "").lower()
    metric_level = subject_kind != "entity" and (subject_kind == "metric" or bool(family))
    for clause in _unchanged_clauses(text):
        if _GENERAL_CONTINUITY.search(clause):
            dims = continuity_dimensions(clause, measure)
            if for_basis and dims == {"entity_operational"}:
                continue
            if metric_level and dims == {"entity_operational"}:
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


_COMPETING_PAIRS = frozenset({
    frozenset({"SPLIT", "MERGED"}),
    frozenset({"BASIS_CHANGE", "REDEFINED"}),
    frozenset({"BASIS_CHANGE", "RECLASSIFIED"}),
    frozenset({"BASIS_CHANGE", "SPLIT"}),
    frozenset({"BASIS_CHANGE", "MERGED"}),
})


def competing_structural_changes(changes: list[tuple[str, Statement]]) -> list[tuple[str, Statement]]:
    """Return representative competing statements when incompatible structural changes (e.g. BASIS_CHANGE vs
    REDEFINED, or SPLIT vs MERGED) both appear for the same subject/period and cannot be silently discarded."""
    by_type: dict[str, Statement] = {}
    for kind, stmt in changes:
        by_type.setdefault(kind, stmt)
    kinds = set(by_type)
    if len(kinds) < 2:
        return []
    for pair in _COMPETING_PAIRS:
        if pair <= kinds:
            return [(k, by_type[k]) for k in sorted(kinds)]
    return []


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
    if BASIS in kinds:
        return "BASIS_CHANGE"
    if SPLIT in kinds and SCOPE not in kinds:
        return "SPLIT"
    if MERGE in kinds and SCOPE not in kinds:
        return "MERGED"
    if subject_kind == "entity" and MEMBERSHIP in kinds:
        return "RECLASSIFIED"
    if SCOPE in kinds:
        return "REDEFINED"
    if MEMBERSHIP in kinds:
        return "RECLASSIFIED"
    return None


def anaphoric_continuity_bound(a, usable: list, question) -> bool:
    """True when an authenticated passage immediately follows a subject-bound relationship passage inside the same
    verified block and opens with anaphora ("This change does not represent any change...")."""
    from .passages import _SENTENCE_END
    from .statements import _ANAPHORA
    from ..readers.text_evidence import block_text
    if not _ANAPHORA.match(a.quote.text.strip()):
        return False
    bid, bidx = (a.passage.locator or {}).get("block_id"), (a.passage.locator or {}).get("block_index")
    if bid is None and bidx is None:
        return False
    blocks = list(a.source.document.blocks.items())
    if not (isinstance(bidx, int) and 0 <= bidx < len(blocks)):
        return False
    sents = [s.strip() for s in _SENTENCE_END.split(block_text(blocks[bidx][1].text)) if s.strip()]
    pos_a = next((i for i, s in enumerate(sents) if a.quote.text.strip() in s), None)
    if pos_a is None or pos_a == 0:
        return False
    prev_sent = sents[pos_a - 1]
    return any(
        other is not a and other.source.key == a.source.key
        and (other.names_old or other.names_new)
        and other.quote.purpose == "relationship"
        and (other.passage.locator or {}).get("block_id") == bid
        and (other.passage.locator or {}).get("block_index") == bidx
        and other.quote.text.strip() in prev_sent
        for other in usable
    )


_PAST_DISCONTINUED_DEF = re.compile(
    r"\b(?:divested|discontinued|spun[- ]off|eliminated|(?:was|were)\s+(?:sold|separated)|sale\s+of)\b", re.I
)


def past_old_definition_bound(a, question, proposal_type: str | None = None) -> bool:
    """True ONLY on DISCONTINUED when a cutoff-eligible filing explicitly defines the divested/discontinued old line."""
    from .statements import defines
    if proposal_type != "DISCONTINUED":
        return False
    return bool(a.names_old and _PAST_DISCONTINUED_DEF.search(a.quote.text) and defines(a.quote.text, question.old))


_VAL_CHANGED = re.compile(
    r"\b(?:fold(?:ed|ing)?|mov(?:ed|ing)|transferr(?:ed|ing)|combin(?:ed|ing)|merg(?:ed|ing)|split|"
    r"divided|separat(?:ed|ing)|reorganiz\w*|realign\w*|reclassif\w*|recast|now (?:also )?(?:includes?|"
    r"carries|contains|comprises|excludes?)|no longer (?:includes?|reported)|added to|removed from)\b",
    re.I,
)


def passage_contradiction(a, type_: str, question, change_kinds: set[str], continuity_types: set[str]) -> str | None:
    """Why a relevant passage about the line itself goes against `type_` (blocks the decision)."""
    if not (a.names_old or a.names_new):
        return None
    text = a.quote.text[:160]
    names = tuple(question.old.names) + tuple(question.new.names)
    unaffected = _unaffected_for_line(a.quote.text, names)
    changed = bool(_VAL_CHANGED.search(a.quote.text)) and not unaffected
    if type_ in continuity_types and (a.kinds & change_kinds or changed) and not unaffected:
        return (f"{a.quote.purpose}: states a change ({', '.join(sorted(a.kinds & change_kinds)) or 'wording'}) of the line, "
                f"against {type_}: {text}")
    if type_ not in continuity_types and (unaffected or UNCHANGED in a.kinds and not a.kinds & change_kinds):
        return f"{a.quote.purpose}: states the line unaffected, against {type_}: {text}"
    if a.quote.purpose == "conflict":
        return f"conflict: the proposal cites a passage about the line that points the other way: {text}"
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
            for passage in find_definitions(source, line, measure=question.measure):
                if has_target and temporal_problem(passage.text, purpose, question, source, passage) is not None:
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


def changed_conflicts(question, subject_kind: str | None, cutoff: str | None = None, *,
                      strict: bool = False) -> list[Passage]:
    """Wider scope/basis/measurement change cues naming a line that block accepting SAME or RENAMED."""
    sources = eligible_sources(question, cutoff, strict=strict)
    has_target = target_period_of(question) is not None
    all_names = tuple(question.old.names) + tuple(question.new.names)
    found: list[Passage] = []
    for key in question.new_sources + tuple(k for k in sources if k not in question.new_sources):
        if (source := sources.get(key)) is None:
            continue
        old_a, new_a = with_document_aliases(source, question.old), with_document_aliases(source, question.new)
        for block_id, index, sentence in source.sentences():
            on_old, on_new = old_a.found_in(sentence), new_a.found_in(sentence)
            if not (on_old or on_new):
                continue
            if key not in question.new_sources and not (on_old and on_new and {core(n) for n in on_old} != {core(n) for n in on_new}):
                continue
            cleaned = _BLANKET.sub(" ", sentence)
            if is_off_topic(cleaned, question.measure):
                continue
            if _BOILERPLATE.search(cleaned) or (_VARIANCE.search(cleaned) and not _STRUCTURAL.search(cleaned)):
                continue
            if has_target and temporal_problem(sentence, "conflict", question, source,
                                               source.sentence_passage(block_id, index, sentence)) is not None:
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


def registry_conflict_evidence(question, statements: list[Statement], group: tuple[str, Statement] | None,
                               subject_kind: str | None) -> tuple[list[str], list[tuple[str, Passage]]]:
    """Check eligible current-filing disclosures for evidence contradicting an ESTABLISHED registry link (C2)."""
    from .statements import REVISED
    reasons: list[str] = []
    quotes: list[tuple[str, Passage]] = []
    for s in statements:
        if (t := change_type(s, question.measure, subject_kind, question.canonical_metric)) is not None:
            reasons.append(f"current filing states {t}: {s.passage.text[:200]}")
            quotes.append(("conflict", s.passage))
            return reasons, quotes
        if REVISED in s.kinds and CORRECTION not in s.kinds and not s.changes:
            reasons.append(f"current filing states an unattributed revision: {s.passage.text[:200]}")
            quotes.append(("conflict", s.passage))
            return reasons, quotes
    if group is not None:
        g_kind, g_stmt = group
        reasons.append(f"current filing states breakdown-wide {g_kind}: {g_stmt.passage.text[:200]}")
        quotes.append(("conflict", g_stmt.passage))
        return reasons, quotes
    if (cues := changed_conflicts(question, subject_kind)):
        reasons.append(f"current filing states a scope, basis, or measurement change: {cues[0].text[:200]}")
        quotes.append(("conflict", cues[0]))
    return reasons, quotes


def build_candidate(question, statements: list[Statement]):
    from .candidates import COMPARATIVE, ISSUER_REFERENCE, Candidate, label_signals, number_signals
    candidate = Candidate(" / ".join(question.old.names) or "?")
    for old in question.old.names:
        for new in question.new.names:
            for signal in label_signals(old, new):
                candidate.add(signal, old=old, new=new)
    eligible = eligible_sources(question)
    for overlap in question.overlaps:
        if overlap.new_source in eligible and overlap.new_row:
            candidate.add(COMPARATIVE, source=overlap.new_source, row=overlap.new_row, period=overlap.period)
    eligible_overlaps = [o for o in question.overlaps
                         if (o.old_source not in question.sources or o.old_source in eligible)
                         and (o.new_source not in question.sources or o.new_source in eligible)]
    number_signals(candidate, [(o.old, o.new, o.period) for o in eligible_overlaps])
    for statement in statements:
        if statement.names_both:
            candidate.add(ISSUER_REFERENCE, source=statement.passage.source, kinds=sorted(statement.kinds))
    return candidate


def also_relationships(kind: str, statements: list[Statement], renames: list[Statement], measure: str | None = None,
                       subject_kind: str | None = None, canonical_metric: str | None = None) -> list[dict]:
    """Every other relationship the issuer states beside the decided one, with the sentence that states it."""
    out, seen = [], {kind}
    for statement in statements:
        for other in filter(None, (change_type(statement, measure, subject_kind, canonical_metric),
                                   "RENAMED" if statement in renames else None)):
            if other not in seen:
                seen.add(other)
                out.append({"type": other, "source": statement.passage.source, "quote": statement.passage.text[:300]})
    return out


_ISSUER_COST_METRIC = re.compile(
    r"\b(?:segment\s+expenses?|property(?:\s+and\s+maintenance)?\s+expenses?|operating\s+expenses?|"
    r"cost\s+of\s+(?:revenue|sales|goods\s+sold)|SG&A|R&D|research\s+and\s+development|expense\s+categories)\b",
    re.I,
)
_ISSUER_POSITION_METRIC = re.compile(
    r"\b(?:reserves?\s+for\s+losses(?:\s+and\s+(?:loss\s+adjustment\s+expenses?|LAE))?|"
    r"remaining\s+performance\s+obligations?|\bRPO\b|backlog|deferred\s+revenue|total\s+assets|total\s+liabilities|long-term\s+debt)\b",
    re.I,
)
_ISSUER_CASH_FLOW_METRIC = re.compile(r"\bfree\s+cash\s+flows?\b|\boperating\s+cash\s+flows?\b", re.I)
_ISSUER_VOLUME_METRIC = re.compile(r"\b(?:GMV|TPV|billings|bookings|gross\s+bookings)\b", re.I)
_ISSUER_NAMED_KPI = re.compile(
    r"\b(?:ARR|annualized\s+recurring\s+(?:revenue|contract\s+value)|net\s+(?:dollar\s+)?retention|"
    r"same-store\s+sales|comparable\s+sales|RevPAR|ARPU|combined\s+ratio|loss\s+ratio|underwriting\s+results?)\b",
    re.I,
)


def _metric_slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:60]


def resolve_issuer_metric_context(question, *, cutoff=None, strict: bool = False) -> tuple[str | None, str | None]:
    """Resolve bare `measure='other_kpi'` strictly from cutoff-eligible issuer filings (fail-closed when ungrounded).
    Returns `(measure_family, canonical_metric)`. Never invents a metric from labels alone without filing evidence."""
    sc = question.subject_context
    measure = question.measure or (sc.measure_family if sc else None)
    canonical = question.canonical_metric or (sc.canonical_metric if sc else None)
    if measure != "other_kpi" or (canonical and canonical.strip()):
        return measure, canonical
    allowed = eligible_sources(question, cutoff, strict=strict)
    if not allowed:
        return measure, None
    sk = subject_kind_of(question)
    labels = [n for n in (*question.old.names, *question.new.names) if n and len(n.strip()) >= 3]
    if not labels:
        return measure, None

    # Confirm at least one cutoff-eligible filing explicitly mentions the subject line.
    matched_sents: list[str] = []
    for source in allowed.values():
        old_a = with_document_aliases(source, question.old)
        new_a = with_document_aliases(source, question.new)
        for _, _, sent in source.sentences():
            if old_a.found_in(sent) or new_a.found_in(sent):
                matched_sents.append(sent)
                if len(matched_sents) >= 20:
                    break
        if len(matched_sents) >= 20:
            break
    if not matched_sents:
        return measure, None

    # Entity-level subjects (e.g., corporate or segment renames) are grounded in entity identity once filing-confirmed.
    if sk == "entity":
        return "other_kpi", "entity_identity"

    # Metric-level subjects require BOTH the line label and a cutoff-eligible issuer sentence to establish the metric.
    label_text = " ".join(labels)
    joined_sents = " ".join(matched_sents)
    primary_slug = _metric_slug(labels[0])
    if not primary_slug:
        return measure, None
    for pat, family in (
        (_ISSUER_COST_METRIC, "cost_expense"),
        (_ISSUER_POSITION_METRIC, "financial_position"),
        (_ISSUER_CASH_FLOW_METRIC, "cash_flow_and_capital"),
        (_ISSUER_VOLUME_METRIC, "business_volume"),
        (_ISSUER_NAMED_KPI, "other_kpi"),
    ):
        if pat.search(label_text) and pat.search(joined_sents):
            return family, primary_slug
    return measure, None


_ROUTINE_MA = re.compile(
    r"\b(?:(?:completed|closed|consummated)\s+the\s+(?:sale|acquisition|purchase|divestiture)\s+of|"
    r"for\s+(?:cash\s+)?consideration\s+of|equity\s+interest\s+in)\b",
    re.I,
)
_SEGMENT_SCOPE_STRUCT = re.compile(
    r"\b(?:redefin\w*|reorganiz\w*|realign\w*|reclassif\w*|recast|restat\w*|moved|transferr\w*|aggregat\w*|"
    r"segment\s+(?:structure|reporting|composition|changes?)|no\s+longer\s+includes?|now\s+includes?|"
    r"previously\s+(?:reported|included)|now\s+spans?\s+\w+\s+reportable\s+segments?)\b",
    re.I,
)


def is_routine_ma_transaction(text: str) -> bool:
    """Routine subsidiary/equity-interest M&A notice without segment reporting-structure change wording
    must not falsely trigger a segment REDEFINED split (`G3`)."""
    return bool(_ROUTINE_MA.search(text)) and not bool(_SEGMENT_SCOPE_STRUCT.search(text))
