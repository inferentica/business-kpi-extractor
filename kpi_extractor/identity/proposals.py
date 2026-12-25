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
from .contracts import MEASURES
from .passages import Passage, SourceText, find_verbatim, normalize, reopen
from .resolver import CONFLICTING, DECIDED, PROPOSED, UNRESOLVED, Question, Resolution
from .statements import (_STRUCTURAL, _VARIANCE, BASIS, BEGUN, CORRECTION, ENDED, MEMBERSHIP, MERGE, RENAME, SCOPE,
                         SPLIT, UNCHANGED, Line, core, defines, find_definitions, find_group_statements, find_statements,
                         is_off_topic, kinds_of, with_document_aliases)
from .temporal import eligible_sources, wrong_period_years
from .verifier_contract import format_period_label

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


# Words around a line's name that make a sentence worth reading for identity (wider than the statement cues: a model
# reads what the patterns did not recognise). Never figures.
_REPORTING = re.compile(
    r"\b(?:segments?|reportable|recast|reclassif\w*|restat\w*|realign\w*|reorganiz\w*|reorganis\w*|renam\w*|formerly|"
    r"previously|combin\w*|merg\w*|moved|transferr\w*|separate\w*|discontinued|divest\w*|spin-?off|spun-?off|eliminat\w*|"
    r"includ\w*|exclud\w*|consists?|comprise\w*|effective|beginning|starting|basis|measure\w*|unchanged|unaffected|"
    r"presentation|conform\w*|allocat\w*|methodolog\w*|adopt\w*|changed (?:the|its|our) names?|began (?:reporting|recognizing|"
    r"presenting|evaluating)|no longer|CODM|chief operating decision maker|segment profit|EBITD?A|"
    r"(?:evaluate|assess)\w*\s+(?:our\s+|segment\s+)?performance|computation\s+of|income\s+from\s+operations)\b",
    re.I,
)
_DATED_HINT = re.compile(r"\b(?:19|20)\d{2}\b|\bQ[1-4]\b|\b(?:first|second|third|fourth)\s+quarter\b|\beffective\b|\bbeginning\b", re.I)
_AMOUNT = re.compile(r"[$€£¥]\s?\d|\b\d[\d,.]*\s?(?:%|percent|million|billion|thousand)\b|\bRMB\s?\d", re.I)


def proposal_context(question: Question, limit: int = 7500, mentions: int = 10) -> list[dict]:
    """The bounded context a model would read, most decisive first, never whole filings and never figures:
    1. issuer statements about either line (temporally-matched first, then undated statements from new_sources), each
       with up to 2 preceding sentences and 1 following sentence in the same block so dated paragraph intros travel
       with their transition sentences;
    2. breakdown-wide changes in the documents that print the new figures (with neighbors);
    3. each side's definition sentences (old line in earlier documents, new line in later ones, reserved before mentions);
    4. other sentences naming a line beside reporting words (new_sources first; prioritizing sentences naming both lines
       or carrying dates; keeping structural transition sentences even when mentioning a dollar/percent impact);
    5. table row labels naming a line (labels only: no figures).
    Each item carries opaque source metadata (role, reporting_period, disclosed_at) when available."""
    from .resolver import _statements      # the resolver's reading of the same documents
    sources = eligible_sources(question)
    ordered_keys = tuple(dict.fromkeys(
        tuple(k for k in question.new_sources if k in sources)
        + tuple(k for k in question.old_sources if k in sources)
        + tuple(sources)
    ))
    out, seen, size = [], set(), 0

    def _meta_of(key: str) -> dict:
        src = sources.get(key)
        if src is None:
            return {}
        m: dict = {}
        in_old, in_new = key in question.old_sources, key in question.new_sources
        if in_old and not in_new:
            m["source_role"] = "old"
        elif in_new and not in_old:
            m["source_role"] = "new"
        elif (src.meta or {}).get("role"):
            m["source_role"] = src.meta["role"]
        if (rp := format_period_label(src.reporting_period)):
            m["reporting_period"] = rp
        if src.disclosed_at:
            m["disclosed_at"] = src.disclosed_at
        return m

    def add(key: str, locator: dict, text: str, role: str, cap: int | None = None) -> bool:
        nonlocal size
        if (key, text) in seen:
            return True
        max_sz = limit if cap is None else min(limit, cap)
        if size + len(text) > max_sz:
            return False
        seen.add((key, text))
        out.append({"document": key, "locator": locator, "role": role, "text": text, **_meta_of(key)})
        size += len(text)
        return True

    def neighbours(source: SourceText, passage: Passage, before: int = 2, after: int = 1) -> list[tuple[dict, str]]:
        sentences = list(source.sentences())
        index = next((i for i, (b, _, t) in enumerate(sentences)
                      if b == passage.locator.get("block_id") and t in passage.text), None)
        if index is None:
            return []
        idxs = [i for i in range(index - before, index + after + 1)
                if i != index and 0 <= i < len(sentences) and sentences[i][0] == sentences[index][0]]
        return [(source.sentence_passage(*sentences[i]).locator, sentences[i][2]) for i in idxs]

    # Reserve ~30% of budget so old and new definitions (including every constituent part) are never starved.
    stmt_cap = int(limit * 0.68)
    # 1a. Temporally-matched statements first.
    for statement in _statements(question):
        if (source := sources.get(statement.passage.source)) is None:
            continue
        if not add(source.key, statement.passage.locator, statement.passage.text, "statement", cap=stmt_cap):
            break
        for locator, text in neighbours(source, statement.passage):
            add(source.key, locator, text, "context", cap=stmt_cap)
    # 1b. Additional raw statements from new_sources (dated transition sentences prioritized over undated summaries).
    for key in question.new_sources or ordered_keys:
        if (source := sources.get(key)) is None:
            continue
        raw_stmts = sorted(
            find_statements(source, question.old, question.new, measure=question.measure),
            key=lambda s: (not bool(_DATED_HINT.search(s.passage.text)), not bool(s.names_both)),
        )
        for statement in raw_stmts[:6]:
            if not add(source.key, statement.passage.locator, statement.passage.text, "statement", cap=stmt_cap):
                break
            for locator, text in neighbours(source, statement.passage):
                add(source.key, locator, text, "context", cap=stmt_cap)
    # 2. Breakdown-wide changes in new_sources (with neighbors).
    for key in question.new_sources or ordered_keys:
        if (source := sources.get(key)) is not None:
            for statement in find_group_statements(source, question.old, question.new)[:4]:
                if not add(key, statement.passage.locator, statement.passage.text, "breakdown_change", cap=stmt_cap):
                    break
                for locator, text in neighbours(source, statement.passage, before=1, after=1):
                    add(key, locator, text, "context", cap=stmt_cap)
    # 3. Definitions: allocate dedicated per-side budget and iterate per constituent part (for MERGED/SPLIT).
    old_cap = int(limit * 0.84)
    for side, line, keys, side_cap in (
        ("old", question.old, question.old_sources, old_cap),
        ("new", question.new, question.new_sources, limit),
    ):
        part_lines = [Line(parts=(p,), names=p) for p in line.parts] if len(line.parts) > 1 else [line]
        side_keys = tuple(k for k in keys if k in sources)
        fallback_keys = tuple(k for k in ordered_keys if k not in keys)
        for pline in part_lines:
            found_any = False
            per_src_lim = 1 if len(part_lines) > 1 else 2
            for key in side_keys + fallback_keys:
                if (source := sources.get(key)) is None:
                    continue
                for passage in find_definitions(source, pline, limit=per_src_lim, measure=question.measure):
                    found_any = True
                    if not add(key, passage.locator, passage.text, f"{side}_definition" if key in keys else "definition", cap=side_cap):
                        break
            if not found_any:
                # Fallback: top non-variance, non-amount descriptive sentences naming this part in its own side's sources.
                added_fb = 0
                for key in side_keys:
                    if (source := sources.get(key)) is None:
                        continue
                    aliased = with_document_aliases(source, pline)
                    for block_id, index, sentence in source.sentences():
                        if (key, sentence) in seen or not aliased.found_in(sentence):
                            continue
                        if _AMOUNT.search(sentence) or _VARIANCE.search(sentence) or is_off_topic(sentence, question.measure):
                            continue
                        if _REPORTING.search(sentence) or _STRUCTURAL.search(sentence):
                            p = source.sentence_passage(block_id, index, sentence)
                            if not add(key, p.locator, sentence, f"{side}_definition", cap=side_cap):
                                break
                            for nloc, ntxt in neighbours(source, p, before=0, after=1):
                                add(key, nloc, ntxt, "context", cap=side_cap)
                            added_fb += 1
                            if added_fb >= 2:
                                break
                    if added_fb >= 2:
                        break
    # 4. High-signal mentions (new_sources first; prioritize naming both lines, dated, or structural cues).
    for key in ordered_keys:
        source = sources[key]
        old_a, new_a = with_document_aliases(source, question.old), with_document_aliases(source, question.new)
        cands: list[tuple[tuple[int, int, int], str, int, str]] = []
        for block_id, index, sentence in source.sentences():
            if (key, sentence) in seen or not _REPORTING.search(sentence):
                continue
            on_old, on_new = bool(old_a.found_in(sentence)), bool(new_a.found_in(sentence))
            if not (on_old or on_new):
                continue
            if _AMOUNT.search(sentence) and not _STRUCTURAL.search(sentence):
                continue
            if _VARIANCE.search(sentence) and not _STRUCTURAL.search(sentence):
                continue
            rank = (int(on_old and on_new), int(bool(_STRUCTURAL.search(sentence))), int(bool(_DATED_HINT.search(sentence))))
            cands.append((rank, block_id, index, sentence))
        cands.sort(key=lambda item: item[0], reverse=True)
        for _, block_id, index, sentence in cands[:mentions]:
            p = source.sentence_passage(block_id, index, sentence)
            if not add(key, p.locator, sentence, "mention"):
                return out
            if _STRUCTURAL.search(sentence):
                for locator, text in neighbours(source, p, before=1, after=0):
                    add(key, locator, text, "context")
    # 5. Table row labels (labels only: no figures).
    for key in ordered_keys:
        source = sources[key]
        old_a, new_a = with_document_aliases(source, question.old), with_document_aliases(source, question.new)
        for table_index, row_index, label, _ in source.rows():
            if old_a.found_in(label) or new_a.found_in(label):
                if not add(key, {"table_index": table_index, "row_index": row_index, "row_label": label}, label, "row_label"):
                    return out
    return out


def _locate(quote: ProposedQuote, source: SourceText) -> Passage | None:
    """The quotation reopened at its location (given, or the one block that holds it verbatim)."""
    if quote.locator:
        locator = {k: quote.locator[k] for k in ("block_id", "block_index", "block_sha256") if k in quote.locator}
        return Passage(source.key, "text", locator, quote.text, True) if reopen(source, locator, quote.text, "text") else None
    places = find_verbatim(source, quote.text)
    return Passage(source.key, "text", places[0], quote.text, True) if len(places) == 1 else None


# The measure a passage is about, when it names a specific financial metric (a quotation about operating income is no
# evidence for a revenue series). Everyday business-description nouns ("customers", "loans", "deposits", "equity") in a
# segment description do NOT make it about a different metric; only concrete metric/statement terms count here.
_METRIC_CONFLICT_PATTERNS: dict[str, re.Pattern[str]] = {
    "revenue": re.compile(r"\b(?:revenues?|net sales|sales|turnover)\b", re.I),
    "operating_income": re.compile(r"\b(?:operating (?:income|profit|loss)|segment (?:profit|income|operating income)|"
                                   r"(?:adjusted )?EBITD?A|profit or loss)\b", re.I),
    "assets": re.compile(r"\b(?:total assets|segment assets|identifiable assets|goodwill|intangibles?)\b", re.I),
    "users": re.compile(r"\b(?:(?:active |paying |monthly |daily )?users|(?:paid )?subscribers|DAUs?|MAUs?|customer count)\b", re.I),
    "cash_flow": re.compile(r"\b(?:free cash flows?|operating cash flows?|cash flows? (?:from|used in) operating|"
                            r"cash provided by operating|FCF)\b", re.I),
    "margin": re.compile(r"\b(?:gross margins?|operating margins?|EBITD?A margins?|net margins?|profit margins?)\b", re.I),
    "units": re.compile(r"\b(?:units? sold|units? delivered|deliveries|shipments?|vehicles? delivered|bookings?)\b", re.I),
    "profitability": re.compile(r"\b(?:operating (?:income|profit|loss)|segment (?:profit|income|operating income)|"
                                r"(?:adjusted )?EBITD?A|net income|gross profit|profit or loss)\b", re.I),
    "cost_expense": re.compile(r"\b(?:cost of (?:revenue|sales|goods sold)|operating expenses?|selling,? general|"
                               r"research and development|R&D|SG&A|capex|capital expenditures?|interest expense|depreciation|"
                               r"stock-based compensation|share-based compensation)\b", re.I),
    "financial_position": re.compile(r"\b(?:total assets|segment assets|total liabilities|stockholders'? equity|shareholders'? equity|"
                                     r"goodwill|intangibles?|remaining performance obligation|RPO|backlog|deferred revenue|total debt)\b", re.I),
    "client_assets_and_flows": re.compile(r"\b(?:assets under management|AUM|client assets|assets under custody|AUC|"
                                          r"assets under administration|AUA|net new assets|net inflows?|net outflows?|advisory assets)\b", re.I),
    "cash_flow_and_capital": re.compile(r"\b(?:free cash flows?|operating cash flows?|cash flows? (?:from|used in) operating|"
                                        r"cash provided by operating|FCF|dividends?|repurchases?|buybacks?)\b", re.I),
    "business_volume": re.compile(r"\b(?:gross bookings?|payments? volume|processed transactions?|TPV|GMV|"
                                  r"deliveries|shipments?|vehicles? delivered|unit sales|units? sold)\b", re.I),
    "operating_scale_and_activity": re.compile(r"\b(?:(?:active |paying )?users|(?:paid )?subscribers|DAUs?|MAUs?|memberships?|occupancy)\b", re.I),
    "market_benchmark": re.compile(r"\b(?:market share|LIBOR|SOFR|fed funds|spot price)\b", re.I),
}
# Equivalent legacy <-> FDT-S2 families that must never trigger a false cross-measure conflict with each other.
_COMPATIBLE_MEASURE_FAMILIES: dict[str, frozenset[str]] = {
    "operating_income": frozenset({"operating_income", "profitability"}),
    "profitability": frozenset({"operating_income", "profitability"}),
    "assets": frozenset({"assets", "financial_position", "client_assets_and_flows"}),
    "financial_position": frozenset({"assets", "financial_position"}),
    "client_assets_and_flows": frozenset({"assets", "client_assets_and_flows"}),
    "cash_flow": frozenset({"cash_flow", "cash_flow_and_capital"}),
    "cash_flow_and_capital": frozenset({"cash_flow", "cash_flow_and_capital"}),
    "users": frozenset({"users", "operating_scale_and_activity"}),
    "operating_scale_and_activity": frozenset({"users", "operating_scale_and_activity"}),
    "units": frozenset({"units", "business_volume"}),
    "business_volume": frozenset({"units", "business_volume"}),
}


def _wrong_measure(text: str, measure: str | None) -> str | None:
    """The other measure the passage is about, when the question's measure is known and the passage names only others."""
    from .continuity import measure_family
    family = measure_family(measure)
    if not family or family not in MEASURES:
        return None
    named = [name for name, pattern in _METRIC_CONFLICT_PATTERNS.items() if pattern.search(text)]
    if family in ("other_kpi", "unclassified"):
        return named[0] if named else None
    allowed = _COMPATIBLE_MEASURE_FAMILIES.get(family, frozenset({family}))
    return None if not named or any(n in allowed for n in named) else named[0]


def _wrong_period(text: str, period: dict | None) -> list[int]:
    """Years that conflict with `period` (delegated to `temporal.wrong_period_years`, no ±1 tolerance)."""
    return wrong_period_years(text, period)


def _names_both(text: str, question: Question) -> bool:
    olds, news = question.old.found_in(text), question.new.found_in(text)
    return bool(olds) and bool(news) and {core(n) for n in olds} != {core(n) for n in news}


def _subject_problem(quote: ProposedQuote, kinds: frozenset[str], question: Question, proposal: Proposal,
                     source: SourceText) -> str | None:
    """Why a found, line-naming relationship quotation still does not say what the proposal needs it to say about these
    lines; None when it does."""
    text, type_ = quote.text, proposal.type
    if type_ == "RENAMED" and not _names_both(text, question):
        footnote = re.search(r"\bformerly\b", text, re.I) and question.old.found_in(text) and any(
            question.new.found_in(label) for _, _, label, _ in source.rows())
        if not footnote:
            return "relationship: a rename must name the old and the new line (or be a \"formerly\" note beside the new " \
                   "line's row); this one names another line's rename"
    if type_ == "SPLIT" and not (question.old.found_in(text) and question.new.found_in(text)) \
            and len({core(n) for n in question.new.found_in(text)}) < 2:
        return "relationship: a split names the line it divides and what it divides into"
    if type_ == "MERGED" and not (question.old.found_in(text) and question.new.found_in(text)) \
            and len({core(n) for n in question.old.found_in(text)}) < 2:
        return "relationship: a merger names the lines it combines and what they combine into"
    if type_ not in ("SAME", "RENAMED") and UNCHANGED in kinds:
        return "relationship: the passage says the change did not affect the line (an unrelated change)"
    if is_off_topic(text, question.measure):
        return "relationship: the passage is about balance-sheet, tax or compensation items, not the line's reported figures"
    return None


def _definition_text(text: str, line) -> str:
    """A definition sentence with the line's own names taken out, for comparing two periods' definitions."""
    folded = normalize(text).lower()
    for name in sorted(line.names, key=len, reverse=True):
        folded = folded.replace(normalize(name).lower(), "<line>")
    return " ".join(re.sub(r"[^\w<>]+", " ", folded).split())


def _same_definition(quote: ProposedQuote, proposal: Proposal, question: Question) -> bool:
    """Whether a continuity quotation is the new line's definition, printed word for word (names aside) as the old
    line's definition the proposal also quotes from another document: the issuer's own unchanged definition."""
    if not defines(quote.text, question.new):
        return False
    mine = _definition_text(quote.text, question.new)
    return any(other.purpose == "old_definition" and other.document != quote.document
               and defines(other.text, question.old) and _definition_text(other.text, question.old) == mine
               for other in proposal.quotations)


def validate(proposal: Proposal, question: Question) -> tuple[Resolution, list[str]]:
    """What the proposal establishes for the question, and every reason a part of it was refused.

    Each quotation is checked in four steps, each a separate refusal: found verbatim at its place (not fabricated or
    mislocated); names the old or the new line (its subject); concerns the question's measure and period (its financial
    context); says what the proposed type needs (its support). Then the proposal as a whole: its accepted passages must
    not contradict each other, and the documents of the question must hold no issuer statement against it that the
    proposal left out (continuity beside a stated change, a change beside a stated "unchanged")."""
    from .resolver import _statements, _change_type
    from .temporal import eligible_sources
    refused: list[str] = []
    sources = eligible_sources(question)
    base = dict(method="model_assisted", missing=list(proposal.missing_evidence), questions=list(proposal.open_questions),
                conflicting=list(proposal.conflicting_evidence))
    if proposal.type == "UNCERTAIN":
        return Resolution(UNRESOLVED, rationale="the proposal abstains", **base), refused
    quotes: list[tuple[str, Passage]] = []
    stated: dict[str, set[str]] = {}       # purpose -> kinds the accepted quotations state
    by_definition = False                  # continuity rests on the old definition repeated word for word
    for quote in proposal.quotations:
        source = sources.get(quote.document)
        if source is None:
            why = "disclosed after cutoff" if quote.document in question.sources else "outside the question"
            refused.append(f"{quote.purpose}: cites a document {why} ({quote.document})")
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
        if (other := _wrong_measure(quote.text, question.measure)) is not None and quote.purpose != "conflict":
            refused.append(f"{quote.purpose}: is about {other.replace('_', ' ')}, not the series' {question.measure.replace('_', ' ')}")
            continue
        if quote.purpose != "old_definition" and (years := _wrong_period(quote.text, question.period)):
            refused.append(f"{quote.purpose}: dates itself to {', '.join(map(str, years))}, not the period's fiscal year "
                           f"{question.period.get('fiscal_year')}")
            continue
        if quote.purpose == "relationship":
            if proposal.type in ("SAME", "RENAMED") and kinds & _CHANGE_KINDS:
                refused.append(f"relationship: states a change ({', '.join(sorted(kinds & _CHANGE_KINDS))}), "
                               f"which contradicts {proposal.type}")
                continue
            if not kinds & SUPPORTS[proposal.type]:
                refused.append(f"relationship: states no {proposal.type} ({', '.join(sorted(kinds)) or 'no change'})")
                continue
            if (problem := _subject_problem(quote, kinds, question, proposal, source)) is not None:
                refused.append(problem)
                continue
        if quote.purpose == "continuity" and not (kinds & {UNCHANGED, CORRECTION} and not kinds & _CHANGE_KINDS):
            if not _same_definition(quote, proposal, question):
                refused.append("continuity: states neither that the line is unchanged nor the old line's definition word "
                               "for word")
                continue
            by_definition = True
        if quote.purpose in ("old_definition", "new_definition"):
            side = names_old if quote.purpose == "old_definition" else names_new
            line = question.old if quote.purpose == "old_definition" else question.new
            if not side or not (defines(quote.text, line) or kinds & SUPPORTS.get(proposal.type, set())):
                refused.append(f"{quote.purpose}: does not define the {quote.purpose.split('_')[0]} line")
                continue
        quotes.append((quote.purpose, passage))
        stated.setdefault(quote.purpose, set()).update(kinds)
    purposes = {purpose for purpose, _ in quotes}
    if by_definition and "old_definition" not in purposes:      # the definition it repeats was itself refused
        quotes = [(purpose, passage) for purpose, passage in quotes if purpose != "continuity"]
        purposes.discard("continuity")
        refused.append("continuity: the old definition it repeats was not established")
    if not purposes & {"relationship", "continuity"}:
        why = "no relevant quotation found verbatim supports the proposed relationship"
        if _NUMBER_REASON.search(proposal.explanation):
            why += "; matching figures never establish identity"
        return Resolution(UNRESOLVED, proposed=proposal.type, rationale=f"proposal refused: {why}",
                          quotes=quotes, **base), refused + [why]
    continuity = proposal.type in ("SAME", "RENAMED")
    if continuity and proposal.conflicting_evidence:
        why = "continuity proposed beside its own conflicting evidence"
        return Resolution(CONFLICTING, proposed=proposal.type, rationale=f"proposal refused: {why}", quotes=quotes,
                          **base), refused + [why]
    # The proposal's own accepted passages, read together.
    own = set().union(*(kinds for purpose, kinds in stated.items() if purpose != "conflict"))
    if continuity and own & _CHANGE_KINDS or not continuity and UNCHANGED in own and not own & _CHANGE_KINDS:
        why = "the proposal's own passages contradict each other (a change and continuity)"
        return Resolution(CONFLICTING, proposed=proposal.type, rationale=f"proposal refused: {why}", quotes=quotes,
                          **base), refused + [why]
    # The issuer's statements in the question's documents that the proposal left out.
    cited = {passage.text for _, passage in quotes}
    against = []
    for statement in _statements(question):
        if any(statement.passage.text in c or c in statement.passage.text for c in cited):
            continue
        changed = _change_type(statement)
        if continuity and changed is not None:
            against.append(f"the issuer states a {changed} of the line: {statement.passage.text[:200]}")
        elif not continuity and UNCHANGED in statement.kinds and not statement.changes and statement.old:
            against.append(f"the issuer states the line unchanged: {statement.passage.text[:200]}")
    if against:
        disclosed = bool(proposal.conflicting_evidence)
        why = ("the documents hold conflicting issuer statements" if disclosed else
               "the proposal omits conflicting issuer statements in the documents")
        return Resolution(CONFLICTING, proposed=proposal.type, rationale=f"proposal refused: {why}", quotes=quotes,
                          **{**base, "conflicting": base["conflicting"] + against}), refused + [why]
    out = Resolution(DECIDED, proposal.type, proposed=proposal.type, decided_by=f"model:{proposal.proposal_id}",
                     quotes=quotes, rationale=proposal.explanation[:1000], **base)
    if not out.complete:
        out.outcome, out.type, out.decided_by = PROPOSED, "UNCERTAIN", None
        out.missing.append("the old and the new definition, quoted and relevant")
    return out, refused
