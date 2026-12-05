"""Sentence discovery: operating metrics an issuer prints in supported sentence patterns, and the issuer's own statements of
a reporting change. Code reads every figure (readers.text_evidence finds it in the quote and reopens it); nothing here
types a number, and a model, where one is used later, may only point at the sentence.

Supported metric pattern (one sentence, its period stated in the same block):
    "<Metric> revenue increased 27% to $214.4 billion"  /  "<Metric> grew 12% to $5.1 million"
The metric's name, the printed amount with its scale word, the growth it was reported with, and the period ("fiscal year
2026", "the quarter ended June 30, 2026") are all required; a range, an approximation ("approximately", "more than",
"over"), a growth rate without an amount or a figure without a period is not read. The meaning recorded is the measure the
sentence states (revenue, bookings, remaining performance obligation, ...), never inferred from the value.

Reorganization statements are quotations for the decisions they support: a combination ("were combined into a new
segment called “X”"), a recast ("reflected in all historical periods presented") and continuity ("remain unchanged").
Each is an exact substring of its block, reopened in the document's bytes before it is offered as reproducible.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from ..documents.document import Document, parse_document
from ..readers.text_evidence import block_text, printed_figures, text_evidence
from ..registry.requests import Quote, text_block_sha256
from .model import Discovery, Reading, normalized, slug

_SENTENCE = re.compile(r"[^.•;]*?(?:\.(?=\s|$)|•|;|$)")
_METRIC = re.compile(
    r"(?P<metric>[A-Z][A-Za-z0-9&’'\- ]{2,80}?)\s+(?P<verb>increased|decreased|grew|declined|rose|fell)\s+"
    r"(?P<growth>\d+(?:\.\d+)?)%\s+(?:year[- ]over[- ]year\s+)?to\s+(?P<amount>\$\s?\d[\d,]*(?:\.\d+)?\s+(?:billion|million))\b")
_HEDGES = re.compile(r"\b(?:approximately|about|nearly|more than|over|at least|up to|between|range|ranging)\b", re.I)
_FISCAL_YEAR = re.compile(r"\bfiscal (?:year )?((?:19|20)\d{2})\b", re.I)
_QUARTER_ENDED = re.compile(r"\b(?:quarter|three months) ended (January|February|March|April|May|June|July|August|September|"
                            r"October|November|December) (\d{1,2}), ((?:19|20)\d{2})", re.I)
_SCALES = {"billion": Decimal(10) ** 9, "million": Decimal(10) ** 6}
_MONTHS = {m: i + 1 for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                           "september", "october", "november", "december"])}
_MEASURES = (("remaining performance obligation", "remaining_performance_obligation"), ("bookings", "bookings"),
             ("revenue", "revenue"), ("sales", "revenue"))

REORGANIZATION = (
    ("relationship", re.compile(r"[^.]*\b(?:were|was|have been|has been)\s+(?:combined|merged|consolidated)\s+into\s+[^.]*?"
                                r"(?:called|named)\s+[“\"][^”\"]+[”\"]")),
    ("basis", re.compile(r"[^.]*\b(?:reflected|recast|retrospectively (?:adjusted|applied))\b[^.]*\b(?:all )?(?:historical|prior)"
                         r" periods(?: presented)?[^.]*\.")),
    ("continuity", re.compile(r"[^.]*\boperating segments?\s+remains?\s+unchanged[^.]*\.")),
)
NEW_NAME = re.compile(r"(?:called|named)\s+[“\"]([^”\"]+?)[.,]?[”\"]")


@dataclass
class Statement:
    purpose: str
    block_id: str
    quote: str
    new_name: str | None = None


def reorganization_statements(document: Document) -> list[Statement]:
    out, seen = [], set()
    for block_id, block in document.blocks.items():
        text = block_text(block.text)
        for purpose, pattern in REORGANIZATION:
            for match in pattern.finditer(text):
                quote = match.group(0).strip(" ”\"")
                if purpose == "relationship" and not quote.endswith(("”", '"')):
                    quote = match.group(0).strip()
                if not quote or quote in seen or text.count(quote) != 1:
                    continue
                seen.add(quote)
                name = NEW_NAME.search(quote)
                out.append(Statement(purpose, block_id, quote, name.group(1).strip() if name else None))
    return out


def quotes_of(statements: list[Statement], document: Document, company_id: str, document_ref: str, raw: bytes | None,
              url: str = "") -> list[Quote]:
    """The statements as registry quotations: reproducible only when the block is found again in the bytes with the same
    text hash and holds the quote once."""
    reopened = parse_document(raw, url or document.source_url) if raw is not None else None
    out = []
    for statement in statements:
        text = block_text(document.blocks[statement.block_id].text)
        again = reopened.blocks.get(statement.block_id) if reopened else None
        ok = again is not None and block_text(again.text) == text and text.count(statement.quote) == 1
        out.append(Quote(ref=f"q_{slug(statement.purpose)}_{hashlib.sha256(statement.quote.encode()).hexdigest()[:10]}",
                         company_id=company_id,
                         purpose=statement.purpose, document_ref=document_ref, quote=statement.quote,
                         locator={"block_index": list(document.blocks).index(statement.block_id),
                                  "block_sha256": text_block_sha256(text), "block_id": statement.block_id},
                         reopened=ok, reader="discovery-sentences"))
    return out


def _period(text: str, fiscal) -> tuple[str, str, str] | None:
    """(fiscal year, period, period end) the block states, or None when it states none or more than one."""
    years = sorted(set(_FISCAL_YEAR.findall(text)))
    quarters = {(m.group(1).lower(), int(m.group(2)), int(m.group(3))) for m in _QUARTER_ENDED.finditer(text)}
    if quarters and len(quarters) == 1:
        month, day, year = next(iter(quarters))
        end = date(year, _MONTHS[month], day)
        return (*fiscal(end, 3), end.isoformat())
    if years:
        # "fiscal year 2026 compared with fiscal year 2025": the period reported is the first one named.
        first = _FISCAL_YEAR.search(text).group(1)
        return first, "FY", ""
    return None


def metric_sentences(document: Document, company_id: str, fiscal, year_end=None, source=None, raw: bytes | None = None,
                     documents=()) -> list[Discovery]:
    """Operating metrics in the supported pattern. `year_end(fiscal_year)` gives a fiscal year's end date."""
    out: dict[str, Discovery] = {}
    for block_id, block in document.blocks.items():
        text = block_text(block.text)
        for match in _METRIC.finditer(text):
            sentence = text[max(text.rfind("•", 0, match.start()), text.rfind(". ", 0, match.start()) + 1, 0):]
            sentence = sentence.lstrip("• ").split("•")[0]
            end_at = sentence.find(match.group("amount")) + len(match.group("amount"))
            quote = sentence[:end_at].strip()
            if not quote or text.count(quote) != 1 or _HEDGES.search(quote):
                continue
            period = _period(text[:match.start()] or text, fiscal)
            if period is None:
                continue
            year, fiscal_period, end = period
            if not end and year_end is not None:
                end = year_end(year).isoformat()
            metric = match.group("metric").strip()
            measure = next((name for words, name in _MEASURES if words in metric.lower() + " revenue"), "revenue")
            amount = match.group("amount")
            figures = [token for token, _ in printed_figures(quote) if token.replace(" ", "") == amount.replace(" ", "")
                       or token == amount]
            if len(figures) != 1:
                continue
            number, scale = re.match(r"\$\s?([\d,]*(?:\.\d+)?)\s+(billion|million)", amount).groups()
            value = Decimal(number.replace(",", "")) * _SCALES[scale]
            try:
                evidence = text_evidence(document, block_id, quote, figures[0], source, raw)
            except ValueError:
                continue
            signature = {"source": "text", "metric": normalized(metric), "measure": measure}
            discovery = out.setdefault(normalized(metric), Discovery(
                "new_text_metric", company_id, signature, metric, "text:" + slug(metric), measure, "business",
                source.document_ref if source else None,
                detail={"quote": quote, "growth_percent": match.group("growth"), "verb": match.group("verb")}))
            discovery.readings.append(Reading(year, fiscal_period, end, int(value) if value == value.to_integral_value()
                                              else value.normalize(), (evidence,), tuple(documents), "current",
                                              source.disclosed_at if source else None))
    return list(out.values())


_DEFINITION = re.compile(r"(?P<name>[A-Z][A-Za-z0-9&’'.\- ]{1,60}?)\s*(?:\(“[^”]{1,20}”\)\s*)?(?:consists|is comprised) of [^•]+")


def definition_statements(document: Document) -> list[Statement]:
    """The issuer's definitions of its lines ("Everyone Everywhere (“E&E”) consists of the world-wide activity of the
    brands …"), each the exact text in its block up to the next bullet; `new_name` is the name defined."""
    out = []
    for block_id, block in document.blocks.items():
        text = block_text(block.text)
        for match in _DEFINITION.finditer(text):
            quote = match.group(0).strip()
            if text.count(quote) == 1:
                out.append(Statement("definition", block_id, quote, match.group("name").strip()))
    return out
