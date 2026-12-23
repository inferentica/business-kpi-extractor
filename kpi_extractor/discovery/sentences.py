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
from ..domain.units import UnitDescriptor
from ..readers.text_evidence import block_text, printed_figures, text_evidence
from ..registry.requests import Quote, text_block_sha256
from .model import Discovery, Reading, normalized, slug

_SENTENCE = re.compile(r"[^.•;]*?(?:\.(?=\s|$)|•|;|$)")
_CUR_ALT = r"(?:US\$|C\$|A\$|CHF\s?|EUR\s?|GBP\s?|JPY\s?|CAD\s?|AUD\s?|RMB\s?|[$€£¥])"
_SCALE_ALT = r"(?:trillion|billion|million|thousand)"
_METRIC = re.compile(
    rf"(?P<metric>[A-Z][A-Za-z0-9&’'\- ]{{2,80}}?)\s+(?P<verb>increased|decreased|grew|declined|rose|fell)\s+"
    rf"(?P<growth>\d+(?:\.\d+)?)%\s+(?:year[- ]over[- ]year\s+)?to\s+"
    rf"(?P<amount>{_CUR_ALT}\s?\d[\d,]*(?:\.\d+)?(?:\s+{_SCALE_ALT})?|\d[\d,]*(?:\.\d+)?\s+{_SCALE_ALT}|\d[\d,]*(?:\.\d+)?%|\d[\d,]*(?:\.\d+)?\s+bps)(?![\w%])")
_STATIC_METRIC = re.compile(
    rf"(?P<metric>[A-Z][A-Za-z0-9&’'\- ]{{2,80}}?)\s+(?P<verb>was|were|totaled|reached|stood at|ended at|equaled)\s+"
    rf"(?P<amount>{_CUR_ALT}\s?\d[\d,]*(?:\.\d+)?(?:\s+{_SCALE_ALT})?|\d[\d,]*(?:\.\d+)?\s+{_SCALE_ALT}|\d[\d,]*(?:\.\d+)?%|\d[\d,]*(?:\.\d+)?\s+bps)(?![\w%])")
_HEDGES = re.compile(r"\b(?:approximately|about|nearly|more than|over|at least|up to|between|range|ranging)\b", re.I)
_FISCAL_YEAR = re.compile(r"\bfiscal (?:year )?((?:19|20)\d{2})\b", re.I)
_QUARTER_ENDED = re.compile(r"\b(?:quarter|three months) ended (January|February|March|April|May|June|July|August|September|"
                            r"October|November|December) (\d{1,2}), ((?:19|20)\d{2})", re.I)
_AS_OF = re.compile(r"\bas of (January|February|March|April|May|June|July|August|September|"
                    r"October|November|December) (\d{1,2}), ((?:19|20)\d{2})", re.I)
_SCALES = {"trillion": Decimal(10) ** 12, "billion": Decimal(10) ** 9, "million": Decimal(10) ** 6, "thousand": Decimal(10) ** 3}
_CURRENCY_MAP = {"US$": "USD", "C$": "CAD", "A$": "AUD", "CHF": "CHF", "EUR": "EUR", "GBP": "GBP", "JPY": "JPY",
                 "CAD": "CAD", "AUD": "AUD", "RMB": "CNY", "€": "EUR", "£": "GBP", "¥": "JPY", "$": "USD"}
_MONTHS = {m: i + 1 for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                           "september", "october", "november", "december"])}
_MEASURES = (
    ("remaining performance obligation", "remaining_performance_obligation"),
    ("assets under management", "client_assets_and_flows"),
    ("aum", "client_assets_and_flows"),
    ("backlog", "financial_position"),
    ("bookings", "bookings"),
    ("adjusted ebitda margin", "margin"),
    ("operating margin", "margin"),
    ("gross margin", "margin"),
    ("margin", "margin"),
    ("occupancy", "operating_scale_and_activity"),
    ("adjusted ebitda", "profitability"),
    ("ebitda", "profitability"),
    ("operating income", "operating_income"),
    ("net income", "profitability"),
    ("free cash flow", "cash_flow_and_capital"),
    ("active customers", "operating_statistic"),
    ("paid memberships", "operating_statistic"),
    ("subscribers", "operating_statistic"),
    ("customers", "operating_statistic"),
    ("memberships", "operating_statistic"),
    ("revenue", "revenue"),
    ("sales", "revenue"),
)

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
    quarters = {(m.group(1).lower(), int(m.group(2)), int(m.group(3))) for m in _QUARTER_ENDED.finditer(text)}
    if quarters and len(quarters) == 1:
        month, day, year = next(iter(quarters))
        end = date(year, _MONTHS[month], day)
        return (*fiscal(end, 3), end.isoformat())
    as_ofs = {(m.group(1).lower(), int(m.group(2)), int(m.group(3))) for m in _AS_OF.finditer(text)}
    if as_ofs and len(as_ofs) == 1:
        month, day, year = next(iter(as_ofs))
        end = date(year, _MONTHS[month], day)
        return (*fiscal(end, 3), end.isoformat())
    years = sorted(set(_FISCAL_YEAR.findall(text)))
    if years:
        # "fiscal year 2026 compared with fiscal year 2025": the period reported is the first one named.
        first = _FISCAL_YEAR.search(text).group(1)
        return first, "FY", ""
    return None


def _parse_amount(amount: str) -> tuple[object, str, str | None, dict] | None:
    """Parse a printed sentence amount -> (exact value, unit, currency, unit_descriptor)."""
    text = amount.strip()
    if cur_m := re.fullmatch(rf"({_CUR_ALT})\s?([\d,]*(?:\.\d+)?)(?:\s+({_SCALE_ALT}))?", text):
        prefix, num, scale = cur_m.group(1).strip(), cur_m.group(2), cur_m.group(3)
        currency = _CURRENCY_MAP.get(prefix, "USD")
        val = Decimal(num.replace(",", "")) * _SCALES.get(scale.lower() if scale else "", Decimal(1))
        exact_val = int(val) if val == val.to_integral_value() else val.normalize()
        desc = UnitDescriptor("canonical", "monetary_currency", currency, currency=currency,
                              original_source_representation=text).to_dict()
        return exact_val, "currency", currency, desc
    if pct_m := re.fullmatch(r"([\d,]*(?:\.\d+)?)%", text):
        val = Decimal(pct_m.group(1).replace(",", ""))
        exact_val = int(val) if val == val.to_integral_value() else val.normalize()
        desc = UnitDescriptor("canonical", "percentage", "percent", original_source_representation=text).to_dict()
        return exact_val, "percent", None, desc
    if bps_m := re.fullmatch(r"([\d,]*(?:\.\d+)?)\s+bps", text, re.I):
        val = Decimal(bps_m.group(1).replace(",", ""))
        exact_val = int(val) if val == val.to_integral_value() else val.normalize()
        desc = UnitDescriptor("canonical", "basis_points", "bps", original_source_representation=text).to_dict()
        return exact_val, "bps", None, desc
    if cnt_m := re.fullmatch(rf"([\d,]*(?:\.\d+)?)\s+({_SCALE_ALT})", text, re.I):
        val = Decimal(cnt_m.group(1).replace(",", "")) * _SCALES[cnt_m.group(2).lower()]
        exact_val = int(val) if val == val.to_integral_value() else val.normalize()
        desc = UnitDescriptor("canonical", "discrete_count", "count", original_source_representation=text).to_dict()
        return exact_val, "count", None, desc
    return None


def _measure_for(metric: str) -> str | None:
    """Explicit sentence measure lookup — NEVER forces unfamiliar metrics to `'revenue'`."""
    low = metric.lower()
    return next((name for words, name in _MEASURES if words in low), None)


def metric_sentences(document: Document, company_id: str, fiscal, year_end=None, source=None, raw: bytes | None = None,
                     documents=(), *, include_static: bool = True) -> list[Discovery]:
    """Operating & financial metrics in supported sentence patterns (growth + static, multi-currency, counts, %, bps).
    Unfamiliar sentence measures stay `measure=None` (`classification_status='unclassified'`). Candidate signatures
    exclude mutable `measure` so `candidate_id` survives reclassification."""
    out: dict[str, Discovery] = {}
    patterns = (_METRIC, _STATIC_METRIC) if include_static else (_METRIC,)
    for block_id, block in document.blocks.items():
        text = block_text(block.text)
        seen_spans: set[tuple[int, int]] = set()
        for pattern in patterns:
            for match in pattern.finditer(text):
                if any(a <= match.start() < b or a < match.end() <= b for a, b in seen_spans):
                    continue
                seen_spans.add(match.span())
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
                # Skip prose fragments beginning with verbs/prepositions or very generic pronouns
                if metric.split()[0].lower() in {"this", "that", "it", "they", "which", "there", "these", "those", "the", "a", "an", "in", "on", "for", "at"}:
                    metric = re.sub(r"^(?:the|our|its|total)\s+", "", metric, flags=re.I).strip()
                    if not metric or metric.split()[0].lower() in {"this", "that", "it", "they", "which", "there", "these", "those", "in", "on", "for", "at"}:
                        continue
                amount = match.group("amount")
                parsed = _parse_amount(amount)
                if parsed is None:
                    continue
                value, unit, currency, unit_desc = parsed
                figures = [token for token, _ in printed_figures(quote)
                           if token.replace(" ", "") == amount.replace(" ", "") or token == amount]
                if len(figures) != 1:
                    continue
                try:
                    evidence = text_evidence(document, block_id, quote, figures[0], source, raw)
                except ValueError:
                    continue
                measure = _measure_for(metric)
                cls_status = "classified" if measure is not None else "unclassified"
                uncls_reason = None if measure is not None else "unclassified_sentence_measure"
                signature = {"source": "text", "metric": normalized(metric)}
                detail = {"quote": quote, "verb": match.group("verb")}
                if "growth" in match.groupdict() and match.group("growth"):
                    detail["growth_percent"] = match.group("growth")
                discovery = out.setdefault(normalized(metric), Discovery(
                    "new_text_metric", company_id, signature, metric, "text:" + slug(metric), measure, "business",
                    source.document_ref if source else None, detail=detail,
                    unit=unit, unit_descriptor=unit_desc,
                    classification_status=cls_status, unclassified_reason=uncls_reason))
                discovery.readings.append(Reading(
                    year, fiscal_period, end, value, (evidence,), tuple(documents), "current",
                    source.disclosed_at if source else None,
                    unit=unit, unit_descriptor=unit_desc, currency=currency))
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
