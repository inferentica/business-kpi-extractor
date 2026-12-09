"""Printed-value consistency (contract v2 sections 5 and 8.3): whether an evidence record's printed text denotes its
observation's value, unit and currency. The backend's `publication.printed_value_problem` is the authority; this mirrors
it (and its TypeScript twin `printedValueProblem`) word for word and is tested on the shared cases
(tests/fixtures/evidence_v2_printed/). It never makes two printings one observation.

`filing_currency` is the cited filing's reporting currency (`business_kpi_filings.currency` of the record's accession):
it alone resolves a bare `$` or `¥`; None means none is recorded (the backend refuses the bare sign). The extractor's
publish step may pass `DEFER` when it does not know what the backend holds: a bare sign that can be the observation's
currency is then left to the backend, never claimed here."""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from ..domain.units import ISO_4217_CODES, parse_xbrl_unit, unit_descriptor_problem

_SPACES = re.compile(r"[ \t\n\r\f\v    ]")
_DASH = re.compile(r"^[-–—−]$")
_MARKS = re.compile(r"(US|NT|CA|AU|HK|CN|C|A|R|S)?[$¥]")
_SIGNS = re.compile(r"[€£₩]")
_CODES = "|".join(sorted(ISO_4217_CODES | {"RMB"}))
_ISO = re.compile(rf"(?<![A-Za-z0-9_])({_CODES})(?![A-Za-z0-9_])")
_EDGE_ISO = re.compile(rf"^(?:{_CODES})|(?:{_CODES})$")
_SLASH_UNIT_SUFFIX = re.compile(
    r"/(?:gallons?|gal|cars?|shares?|bbl|boe|mwh|kwh|mcf|user|subscriber|night|sqft|unit|ton|oz|day|trading_day|month|year)$",
    re.I,
)
_TRAILING_UNIT_SUFFIX = re.compile(r"(?:MW|kW|GW|MWh|kWh|GWh|TWh|Wh|MMcf|Bcf|Mcf|MMBtu|bbl|boe|gal|sqft|sqm)$")
_TRAILING_BPS_SUFFIX = re.compile(r"bps$", re.I)
_PHYSICAL_TOKENS = re.compile(r"\b(?:TWh|GWh|MWh|kWh|Wh|GW|MW|kW|MMBtu|MMcf|Bcf|Mcf|bbl|boe|gal|m3|sqm|sqft|km|kg)\b")
_US = re.compile(r"^([0-9]{1,3}(,[0-9]{3})+(\.[0-9]+)?|[0-9]+(\.[0-9]+)?)$")
_EU = re.compile(r"^[0-9]{1,3}(\.[0-9]{3})+(,[0-9]+)?$")
_WORDS = re.compile(r"'000s?|[a-z]+")
_SCALES = {"thousand": 3, "thousands": 3, "k": 3, "'000": 3, "'000s": 3, "million": 6, "millions": 6, "mn": 6, "mm": 6,
           "m": 6, "billion": 9, "billions": 9, "bn": 9, "b": 9}
_EXPLICIT_SCALES = {"thousand": 3, "thousands": 3, "'000": 3, "'000s": 3, "million": 6, "millions": 6, "mn": 6, "mm": 6,
                    "billion": 9, "billions": 9, "bn": 9}
SYMBOLS = (("US$", "USD"), ("NT$", "TWD"), ("CA$", "CAD"), ("AU$", "AUD"), ("HK$", "HKD"), ("CN¥", "CNY"), ("R$", "BRL"),
           ("C$", "CAD"), ("A$", "AUD"), ("S$", "SGD"), ("€", "EUR"), ("£", "GBP"), ("₩", "KRW"))
# Currency words (whole words, case aside), read before symbols and codes; a bare "dollar(s)" or "yen" is a bare sign.
WORDS = (("united states dollars", "USD"), (r"u\.s\. dollars", "USD"), ("us dollars", "USD"), (r"u\.s\.\$", "USD"),
         ("new taiwan dollars", "TWD"), ("hong kong dollars", "HKD"), ("canadian dollars", "CAD"),
         ("australian dollars", "AUD"), ("pounds sterling", "GBP"), ("sterling", "GBP"), ("japanese yen", "JPY"),
         ("swiss francs", "CHF"), ("brazilian reais", "BRL"), ("reais", "BRL"), ("chinese yuan", "CNY"),
         ("renminbi", "CNY"), ("korean won", "KRW"), ("mexican pesos", "MXN"), ("indian rupees", "INR"), ("euros", "EUR"),
         ("euro", "EUR"))
_WORD_PATTERNS = tuple((re.compile(f"(^|[^a-z]){phrase}([^a-z]|$)", re.I), code) for phrase, code in WORDS)
_BARE_WORDS = {"$": re.compile(r"(^|[^a-z])dollars?([^a-z]|$)", re.I), "\u00a5": re.compile(r"(^|[^a-z])yen([^a-z]|$)", re.I)}
SIGN_CURRENCIES = {"$": ("USD", "CAD", "AUD", "HKD", "SGD", "TWD", "NZD", "MXN"), "¥": ("JPY", "CNY")}
ZERO_FORMAT = re.compile(r"(^|:)(fixed-zero|zerodash|numdash)$")
KINDS = ("xbrl", "table", "text", "page")
DEFER = object()       # the caller does not know the filing's reporting currency: the backend decides a bare sign


@dataclass(frozen=True)
class PrintedNumber:
    number: Decimal       # signed
    decimals: int
    percent: bool


def printed_number(text: str | None) -> PrintedNumber | None:
    """The number a printed text shows, or None for a dash or a text that is no number."""
    raw = str(text or "").strip()
    if _DASH.match(_SPACES.sub("", raw)):
        return None
    negative = percent = False
    if raw.startswith("(") and raw.endswith(")"):
        negative, raw = True, raw[1:-1].strip()
    raw = _ISO.sub(" ", raw)
    raw = _SIGNS.sub("", _MARKS.sub("", re.sub(r"u\.s\.\$", "", raw, flags=re.I)))
    s = _SPACES.sub("", raw)
    if re.match(r"^\(.*\)$", s):
        negative, s = True, s[1:-1]
    s = _EDGE_ISO.sub("", s)
    s = _SLASH_UNIT_SUFFIX.sub("", s)
    s = _TRAILING_BPS_SUFFIX.sub("", s)
    s = _TRAILING_UNIT_SUFFIX.sub("", s)
    if s.endswith("%"):
        percent, s = True, s[:-1]
    if s[:1] in ("-", "−"):
        negative, s = True, s[1:]
    if _US.match(s):
        digits = s.replace(",", "")
    elif _EU.match(s):
        digits = s.replace(".", "").replace(",", ".", 1)
    else:
        return None
    try:
        number = Decimal(digits)
    except InvalidOperation:
        return None
    decimals = len(digits.split(".")[1]) if "." in digits else 0
    return PrintedNumber(-number if negative else number, decimals, percent)


def printed_scale(e: dict, unit_descriptor: dict | None = None) -> int | None:
    """The power of ten a non-percent number is printed in; None when the words name two scales."""
    if e.get("kind") == "xbrl":
        scale = ((e.get("locator") or {}).get("ix") or {}).get("scale")
        return int(scale) if isinstance(scale, str) and re.fullmatch(r"-?[0-9]+", scale) else 0
    scale_part = str(e.get("scale_text") or "")
    unit_part = _PHYSICAL_TOKENS.sub(" ", str(e.get("unit_text") or ""))
    is_physical = isinstance(unit_descriptor, dict) and unit_descriptor.get("category") in (
        "physical_quantity", "compound_physical"
    )
    found: set[int] = {_SCALES[w] for w in _WORDS.findall(scale_part.lower()) if w in _SCALES}
    unit_table = _EXPLICIT_SCALES if is_physical else _SCALES
    found |= {unit_table[w] for w in _WORDS.findall(unit_part.lower()) if w in unit_table}
    if len(found) > 1:
        return None
    return found.pop() if found else 0


def printed_currencies(e: dict, filing_currency=None, currency: str | None = None) -> tuple[set, bool]:
    """(the currencies a record establishes, whether a bare `$` or `¥` is left unresolved by the filing's currency).
    With `DEFER`, a bare sign that can be `currency` counts as it (the backend decides it), any other is unresolved."""
    if e.get("kind") == "xbrl":
        unit = str((e.get("locator") or {}).get("unit") or "")
        code, _, _ = parse_xbrl_unit(unit)
        return ({code} if code else set()), False
    found: set = set()
    unresolved = False
    work = f"{e.get('printed_text') or ''} {e.get('unit_text') or ''} {e.get('scale_text') or ''}"
    for pattern, code in _WORD_PATTERNS:
        if pattern.search(work):
            found.add(code)
            work = pattern.sub(r"\1 \2", work)
    bare = {sign for sign, pattern in _BARE_WORDS.items() if pattern.search(work)}
    for symbol, code in SYMBOLS:
        if symbol in work:
            found.add(code)
            work = work.replace(symbol, " ")
    found |= {"CNY" if code == "RMB" else code for code in _ISO.findall(work)}
    for sign, currencies in SIGN_CURRENCIES.items():
        if sign in work or sign in bare:
            resolved = currency if filing_currency is DEFER else filing_currency
            if resolved and resolved in currencies:
                found.add(resolved)
            else:
                unresolved = True
    return found, unresolved


def _plain(value) -> str:
    text = format(Decimal(str(value)), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def zero_dash(e: dict) -> bool:
    """An Inline XBRL zero transform (fixed-zero, zerodash, numdash): its dash is the number 0."""
    fmt = str(((e.get("locator") or {}).get("ix") or {}).get("format") or "")
    return e.get("kind") == "xbrl" and ZERO_FORMAT.search(fmt) is not None


def reporting_currency(filing_currency: str | None, issuer_currencies=()) -> str | None:
    """The currency a bare `$`/`¥`/"dollars"/"yen" resolves to (contract 8.3, `publication.reporting_currency`): the
    record's filing's reporting currency, else the issuer's when all its filings with a known currency agree on one."""
    if filing_currency:
        return filing_currency
    known = {c for c in issuer_currencies if c}
    return known.pop() if len(known) == 1 else None


def printed_value_problem(e: dict, value, unit: str, currency: str | None = None, filing_currency=None,
                          unit_descriptor=None) -> str | None:
    """None when the record's printed text denotes the observation's value, unit and currency (sections 5 and 8.3,
    extended for FDT-S1 typed `unit_descriptor`); otherwise the backend's refusal."""
    kind = e.get("kind")
    if kind not in KINDS or value is None:
        return None
    desc = None
    if unit_descriptor is not None:
        if problem := unit_descriptor_problem(unit_descriptor, unit, currency):
            return problem
        desc = unit_descriptor.to_dict() if hasattr(unit_descriptor, "to_dict") else dict(unit_descriptor)
    try:
        target = Decimal(str(value))
    except InvalidOperation:
        return None
    printed_text = e.get("printed_text")
    refusal = f"evidence {kind} prints {printed_text} which is not {_plain(value)} at the printed scale"
    printed = printed_number(printed_text)
    if printed is None and _DASH.match(_SPACES.sub("", str(printed_text or ""))) and zero_dash(e):
        printed = PrintedNumber(Decimal(0), 0, False)
    if printed is None:
        return None if e.get("completeness") == "partial" else refusal
    words = f"{e.get('printed_text') or ''} {e.get('unit_text') or ''} {e.get('scale_text') or ''}".lower()
    found, unresolved = printed_currencies(e, filing_currency, currency)
    pct = printed.percent or "%" in words or re.search(r"(^|[^a-z])per ?cent", words) is not None
    bps = re.search(r"(^|[^a-z])bps([^a-z]|$)", words) is not None or re.search(r"basis points?", words) is not None
    cat = desc.get("category") if desc is not None else None
    if currency:
        if pct or bps:
            return f"evidence {kind} prints {printed_text} which is not a {currency} amount"
        if unresolved or found != {currency}:
            return f"evidence {kind} prints {printed_text} which does not establish {currency}"
    else:
        if found or unresolved:
            return f"evidence {kind} prints {printed_text} which is a currency amount, not {unit}"
        if cat == "basis_points" or unit == "bps":
            if pct or not bps:
                return f"evidence {kind} prints {printed_text} which is not a {unit} figure"
        elif cat == "percentage" or unit == "percent":
            if bps or not pct:
                return f"evidence {kind} prints {printed_text} which is not a {unit} figure"
        elif cat == "ratio_multiple":
            if pct or bps:
                return f"evidence {kind} prints {printed_text} which is not a {unit} figure"
        elif unit == "ratio":
            if pct:
                return f"evidence {kind} prints {printed_text} which is not a {unit} figure"
        elif pct or bps:
            return f"evidence {kind} prints {printed_text} which is not a {unit} figure"
    exponent = 0
    if not pct and not bps:
        scale = printed_scale(e, unit_descriptor=desc)
        if scale is None:
            return refusal
        exponent = scale
    number = printed.number
    if kind == "xbrl" and ((e.get("locator") or {}).get("ix") or {}).get("sign") == "-" and number > 0:
        number = -number
    shown = (target / (Decimal(10) ** exponent)).quantize(Decimal(1).scaleb(-printed.decimals), rounding=ROUND_HALF_UP)
    return None if shown == number else refusal
