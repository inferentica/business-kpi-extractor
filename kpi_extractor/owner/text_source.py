"""Owner lines read from a sentence (`text` source mapping, schema version 2; contracts X-3, acceptance P2-08).

A `TextSource` names the words that stand just before the figure (built as readers/anchor.py builds its phrase: the same
figure pattern, the same few non-word characters between words), optionally a pattern the sentence must match, which
figure after the words it is, and the unit and scale words printed with it. Reading is code only, no AI, and never a
guess: no sentence, several sentences, a dash where the figure stood, or other unit or scale words than the mapping's
give no figure, with why, and the refresh sends the line to the owner's hand-reading queue.

A mapping reads nothing until it is enabled, and only `enable_text_source` enables it: after `replay_text_source` read
the line's stored quarters again from their documents with this very rule and found no wrong figure (at least two
right, unreadable quarters listed as gaps). Promoting or demoting mappings on their own is Phase 4's, not here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from ..documents.document import Document, TextBlock
from ..domain.derivation import exact
from ..evidence import sha256_hex
from ..readers.anchor import _FIGURE, _LONE_DASH
from .measure import PER_SHARE, SHARE_COUNT
from .resolve import NONE, ONE, Found
from .sources import TEXT_SCALES, YEAR_WORD, TextReplay, TextSource, text_rule_hash
from .text_direction import direction
from .text_headings import period_over
from .text_patterns import figure_word, filled, pattern_matches, prints_zero_percent, sign_of

_FIGURE_RE = re.compile(_FIGURE, re.I)
_DIGITS = re.compile(r"\d(?:[\d,]*\d)?(?:\.\d+)?|\.\d+")
_CURRENCY = re.compile(r"^(US\$|NT\$|[$€£¥])", re.I)
_SCALE = re.compile(r"\b(trillion|billion|million|thousand|bn|mn)\b", re.I)
_SENTENCE_END = re.compile(r"(?<=[.!?])[\"”’]?\s+(?=[A-Z“\"•(])|•")
_CALL = "a text mapping reads by code alone"


@dataclass
class TextReading:
    """What a text source gave in one document: one figure (exact, and where), or why none."""
    found: Found
    exact: Decimal | None = None
    step: float = 1.0                 # what the printed figure is rounded to, in the stored unit
    block_index: int | None = None
    block_sha256: str | None = None
    value_offset: int | None = None
    unit_words: list[str] = field(default_factory=list)


def printed_unit_words(figure: str) -> list[str]:
    """The unit and scale words a printed figure carries, in order: currency, scale, percent ("$60.2 billion" gives
    ["$", "billion"]; "4.6 percent" gives ["%"])."""
    words = []
    if currency := _CURRENCY.match(figure.strip()):
        words.append(currency.group(1).lower())
    if scale := _SCALE.search(figure):
        words.append(scale.group(1).lower())
    if "%" in figure or re.search(r"\bpercent\b", figure, re.I):
        words.append("%")
    return words


def _phrase_words(source: TextSource, period: tuple[str, str] | None) -> list[str] | None:
    """The phrase's words with the fiscal year read in place of "{fy}"; None when the phrase needs a year and none is given."""
    if YEAR_WORD not in source.phrase:
        return source.phrase
    return [str(period[0]) if word == YEAR_WORD else word for word in source.phrase] if period else None


def _phrase(words: list[str]) -> re.Pattern:
    return re.compile(r"\b" + r"[^A-Za-z0-9]{1,6}".join(map(re.escape, words)) + r"\b", re.I)


def _sentence_of(text: str, at: int) -> tuple[int, int]:
    """The bounds of the sentence holding position `at` (a bullet starts one too)."""
    start, end = 0, len(text)
    for cut in _SENTENCE_END.finditer(text):
        if cut.end() <= at:
            start = cut.end()
        elif cut.start() > at:
            end = cut.start()
            break
    return start, end


_QUARTERS = {"Q1": (1, "first"), "Q2": (2, "second"), "Q3": (3, "third"), "Q4": (4, "fourth")}


def period_patterns(source: TextSource, period: tuple[str, str] | None) -> list[re.Pattern] | str:
    """The period guard's words for the period read (fiscal year, fiscal period), or why they cannot be formed."""
    if not source.period_words:
        return []
    of_year = period is not None and period[1] == "FY" and not re.search(r"\{(?:q|quarter)\}", " ".join(source.period_words))
    if period is None or period[1] not in _QUARTERS and not of_year:
        return "the mapping's period guard needs the quarter being read"
    number, word = _QUARTERS.get(period[1], (0, ""))
    year = str(period[0])
    return [re.compile(r"\b" + re.escape(template.format(q=number, quarter=word, fy=year, yy=year[-2:])) + r"\b", re.I)
            for template in source.period_words]


def _text_blocks(document: Document) -> dict:
    """The document's paragraphs, and the sentences a one-cell table holds (Accenture's release prints "New bookings for the
    first quarter ... were $21.45 billion" and its bullets as one cell of a one-column table)."""
    blocks = dict(document.blocks)
    for table_id, table in document.tables.items():
        for index, row in enumerate(table.rows):
            if row and len(row[0] or "") > 60 and not any(row[1:]):
                blocks[f"{table_id}_r{index}"] = TextBlock(f"{table_id}_r{index}", row[0])
    return blocks


def read_text(document: Document | None, source: TextSource, period: tuple[str, str] | None = None) -> TextReading:
    """The one figure the mapping reads in the document; `period` (fiscal year, fiscal period) is the period read, for a
    mapping's period guard."""
    if document is None:
        return TextReading(Found(NONE, reason="the document could not be read"))
    guard = period_patterns(source, period)
    if isinstance(guard, str):
        return TextReading(Found(NONE, reason=guard))
    blocks = _text_blocks(document)
    whole = " ".join(block.text for block in blocks.values()) if source.period_scope == "document" else ""
    if whole and not all(pattern.search(whole) for pattern in guard):
        return TextReading(Found(NONE, reason=f"the document does not name {' '.join(period)}: another period's "
                                              "document is never read"))
    words = _phrase_words(source, period)
    if words is None:
        return TextReading(Found(NONE, reason="the mapping's words name the fiscal year, and none is being read"))
    if (patterns := filled(source.patterns, period)) is None:
        return TextReading(Found(NONE, reason="the mapping's patterns name a quarter or a year that this period does not have"))
    phrase, wanted = _phrase(words) if words else None, " ".join(words) or "of its patterns"
    hits = []
    for index, (block_id, block) in enumerate(blocks.items()):
        for match, start, end in (((m, *_sentence_of(block.text, m.start())) for m in phrase.finditer(block.text)) if phrase
                                  else pattern_matches(patterns, block.text, _SENTENCE_END)):
            if source.sentence and not re.search(source.sentence, block.text[start:end], re.I):
                continue
            if source.period_scope == "sentence" and not all(p.search(block.text[start:end]) for p in guard):
                continue
            if source.period_heading and (period is None or period_over(document, block_id, start) != tuple(map(str, period))):
                continue
            hits.append((index, block_id, block.text, match, end))
    if not hits:
        dated = f" naming {' '.join(period)}" if guard and source.period_scope == "sentence" else ""
        dated += f" under a heading naming {' '.join(map(str, period or ()))}" if source.period_heading else ""
        return TextReading(Found(NONE, reason=f"no sentence{dated} has the words {wanted!r} (the wording changed, the "
                                              "figure is not given, or the sentence is another period's)"))
    readings = [(_read_pattern if source.patterns else _read_hit)(source, wanted, *hit) for hit in hits]
    if len({(reading.exact, tuple(reading.unit_words)) for reading in readings}) > 1 \
            or len(readings) > 1 and any(reading.found.status != ONE for reading in readings):
        return TextReading(Found(NONE, reason=f"{len(hits)} sentences have the words {wanted!r}: which one is meant is "
                                              "not clear, so none is read"))
    # A sentence the filing repeats with the same figure (CDW's 10-K, in its business overview and its discussion) says
    # one thing: the first is cited.
    return readings[0]


def _read_hit(source: TextSource, wanted: str, index: int, block_id: str, text: str, match: re.Match, end: int) -> TextReading:
    """The mapping's figure in one sentence holding its words, or why it gives none."""
    figures = [f for f in _FIGURE_RE.finditer(text, match.end(), end) if re.search(r"\d", f.group(0))]
    if len(figures) <= source.number:
        return TextReading(Found(NONE, reason=f"the sentence after {wanted!r} has no figure number {source.number + 1}"))
    figure = figures[source.number]
    if _LONE_DASH.search(text[match.end():figure.start()]):
        return TextReading(Found(NONE, reason=f"a dash stands after {wanted!r} where the figure was"))
    printed = figure.group(0).strip()
    words = printed_unit_words(printed)
    if words != source.unit_words:
        return TextReading(Found(NONE, reason=f"the figure after {wanted!r} is printed {printed!r} with unit words {words}, "
                                              f"not {source.unit_words}: the unit or scale changed"))
    digits = _DIGITS.search(printed).group(0).replace(",", "")
    negative = "(" in printed and ")" in printed or text[max(figure.start() - 1, 0):figure.start()] in ("-", "−")
    scale = Decimal(int(source.scale)) if float(source.scale).is_integer() else exact(source.scale)
    word = None
    if source.direction_words:
        given = direction(text, match.end(), figures[0].start(), figure.end())
        if given is None or negative:
            return TextReading(Found(NONE, reason=f"the sentence after {wanted!r} does not say whether {printed!r} is a rise "
                                                  "or a fall"))
        negative, word = given[0] < 0, given[1]
    value = Decimal(digits) * scale * (-1 if negative else 1) * source.sign
    decimals = len(digits.split(".")[1]) if "." in digits else 0
    begin = figure.start() + (len(figure.group(0)) - len(figure.group(0).lstrip()))
    quote = text[match.start():begin + len(printed)]
    locator = {"block": block_id, "quote": quote, "value_text": printed, "anchor": wanted, **({"direction": word} if word else {})}
    return TextReading(Found(ONE, float(value), locator=locator), value, float(Decimal(10) ** -decimals) * source.scale,
                       index, sha256_hex(text), begin - match.start(), words)


def _read_pattern(source: TextSource, wanted: str, index: int, block_id: str, text: str, match: re.Match, end: int) -> TextReading:
    """The figure a pattern names, or why it gives none."""
    sentence, raw = match.string, match.group("figure")
    printed, begin = raw.strip(), match.start("figure") + len(raw) - len(raw.lstrip())
    word = figure_word(printed, sentence[match.end("figure"):], growth=source.direction_words, count=source.unit == "count",
                       percent=source.unit == "percent")
    digits, words, direction_word, negative = "0", list(source.unit_words), None, False
    if word is None:
        found = _DIGITS.search(printed)
        if found is None:
            return TextReading(Found(NONE, reason=f"the sentence gives {printed!r}, no figure"))
        digits, words = found.group(0).replace(",", ""), printed_unit_words(printed)
        if words != source.unit_words:
            return TextReading(Found(NONE, reason=f"the figure is printed {printed!r} with unit words {words}, not "
                                                  f"{source.unit_words}: the unit or scale changed"))
        negative = "(" in printed and ")" in printed or sentence[max(begin - 1, 0):begin] in ("-", "−")
        if source.direction_words:
            given = sign_of(match)
            if given is None or negative and given[0] > 0:
                return TextReading(Found(NONE, reason=f"the sentence does not say whether {printed!r} is a rise or a fall"))
            negative, direction_word = given[0] < 0, given[1]
    scale = (Decimal(int(source.scale)) if float(source.scale).is_integer() else exact(source.scale)) if word is None else 1
    value = Decimal(digits if word is None else word) * scale * (-1 if negative else 1) * source.sign
    decimals = len(digits.split(".")[1]) if "." in digits else 0
    quote = match.group(0).strip()
    before = sentence[match.start():begin].strip()
    locator = {"block": block_id, "quote": quote, "value_text": printed, "anchor": before or quote,
               **({"direction": direction_word or printed} if source.direction_words else {})}
    return TextReading(Found(ONE, float(value), locator=locator), value, float(Decimal(10) ** -decimals) * source.scale, index,
                       sha256_hex(text), begin - match.start() - (len(match.group(0)) - len(match.group(0).lstrip())), words)


def resolve_text(document: Document | None, source: TextSource) -> Found:
    return read_text(document, source).found


def text_problems(line: dict, source: TextSource, found: Found | None = None) -> list[str]:
    """What a text source fails for its line: a per-share or share-count phrase for a line that is neither, a percent
    read for an amount or the other way round, or a zero for a line whose figures are not."""
    problems = []
    words = " ".join(source.phrase or source.patterns)
    label = f"{line.get('kpi_label') or ''} {line.get('kpi_key') or ''}".replace("_", " ")
    if (PER_SHARE.search(words) or SHARE_COUNT.search(words)) and not (PER_SHARE.search(label) or SHARE_COUNT.search(label)):
        problems.append(f"its words {words!r} name a per-share figure or share count, the line does not")
    unit = (line.get("unit") or "currency").lower()
    if (unit == "percent") != (source.unit == "percent"):
        problems.append(f"a {unit} line read as a {source.unit} figure")
    if found is not None and found.status == ONE and found.value == 0 and float(line.get("value") or 1) != 0 \
            and re.search(r"\d", printed := found.locator.get("value_text") or "0") \
            and not (source.unit == "percent" and prints_zero_percent(printed)):  # "flat" and "0%" say a zero growth
        problems.append("it gives zero, which proves nothing")
    return problems


def replay_text_source(source: TextSource, history: list[tuple[dict, Document | None]], *, code_version: str,
                       at: str | None = None) -> TextReplay:
    """The mapping read again over the line's stored quarters (each stored row with its own document): a figure equal to
    the stored one exactly is right, any other is wrong, and a quarter it cannot read is a gap, not an error."""
    matched, wrong, gaps = 0, [], []
    for row, document in history:
        label = f"{row['fiscal_period']} {row['fiscal_year']}"
        got = read_text(document, source, (str(row["fiscal_year"]), row["fiscal_period"]))
        if got.found.status != ONE:
            gaps.append(f"{label}: {got.found.reason}")
        elif got.exact == exact(row["value"]):
            matched += 1
        else:
            wrong.append(f"{label}: read {got.found.locator['value_text']!r} = {got.exact}, stored {exact(row['value'])}")
    return TextReplay(at=at or date.today().isoformat(), code_version=code_version, rule=text_rule_hash(source),
                      quarters=len(history), matched=matched, wrong=wrong, gaps=gaps)


class TextMappingRefused(ValueError):
    pass


def enable_text_source(source: TextSource, replay: TextReplay) -> TextSource:
    """The mapping, enabled with its replay; refused unless that replay passed for this very rule."""
    if replay.rule != text_rule_hash(source):
        raise TextMappingRefused("the replay was of another reading rule")
    if not replay.passed:
        why = "; ".join(replay.wrong[:3]) or f"only {replay.matched} quarters read right (at least 2 needed)"
        raise TextMappingRefused(f"the replay did not pass: {why}")
    return TextSource.model_validate({**source.model_dump(), "replay": replay.model_dump(), "enabled": True})


def enabled_text(mapping) -> TextSource | None:
    """The line's text source when it may read (enabled by a passing replay of its rule), else None."""
    return enabled_rule(getattr(mapping, "text", None) if mapping is not None else None)


def enabled_rule(text: TextSource | None) -> TextSource | None:
    if text is None or not text.enabled or text.replay is None or not text.replay.passed \
            or text.replay.rule != text_rule_hash(text):
        return None
    return text


def text_readings(mapping, docs, side: str, read) -> list:
    """The line's sentence reading in this period's filings, as the refresh reads any source: `read(source, ref, origin)`.
    `side` "release" gives a release sentence (read before the report's figure); "report" a report's (or interim
    report's), read last as the filing of record. An annual report's sentence gives the year, not the fourth quarter:
    none is taken from it, and the line goes to the hand queue; a balance line's gives its year-end figure, the fourth
    quarter's, and is read."""
    from .periods import Reading, is_interim
    text = enabled_text(mapping)
    if text is None or (text.document == "release") != (side == "release"):
        return []
    if side == "release":
        return [read(text, docs.release, "release")] if docs.release is not None else []
    if docs.report is None or (text.document == "interim" and not is_interim(docs.report)):
        return []
    if docs.annual and not getattr(mapping, "balance", False):
        # A balance's sentence in the annual report is its year-end figure, the fourth quarter's (HEICO's backlog, "As of
        # October 31, 2026, the Company had $3,049.0 million of remaining performance obligations"): read like a 10-Q's.
        return [Reading(Found(NONE, reason="the annual report's sentence gives the year, not the fourth quarter"),
                        "report", docs.report, f"{docs.report.form} {docs.report.accession}", 1.0, text)]
    return [read(text, docs.report, "report")]


def text_hand_reason(mapping) -> str:
    """Why a line with no code source to read goes to the hand queue."""
    if mapping is not None and mapping.hand:
        return mapping.hand
    if mapping is not None and mapping.text is not None:
        return "its sentence mapping is not enabled (no passing replay of its rule)"
    return "no source is mapped for this line"
