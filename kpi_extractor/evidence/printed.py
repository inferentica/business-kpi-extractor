"""Printed-value consistency (contract v2 section 5): whether an evidence record's printed text can be a printing of its
observation's value. The backend's `publication.printed_value_problem` is the authority; this mirrors it word for word
and is tested on the shared cases (tests/fixtures/evidence_v2_printed/). It never makes two printings one observation.
Section 8.3 (currency and measure) is mirrored from the contract below `measure_problem`, ahead of the shared cases that
will carry it."""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

_SPACES = re.compile(r"[ \t\n\r\f\v    ]")
_DASHES = {"-", "–", "—", "−"}
_US = re.compile(r"^(\d{1,3}(,\d{3})+(\.\d+)?|\d+(\.\d+)?)$")
_EU = re.compile(r"^\d{1,3}(\.\d{3})+(,\d+)?$")
_WORDS = re.compile(r"'000s?|[a-z]+")
_SCALES = {"thousand": 3, "thousands": 3, "k": 3, "'000": 3, "'000s": 3, "million": 6, "millions": 6, "mn": 6, "mm": 6,
           "m": 6, "billion": 9, "billions": 9, "bn": 9, "b": 9}
KINDS = ("xbrl", "table", "text", "page")
UNCHECKED = object()   # `printed_value_problem` without a currency: only section 5 is judged (the section 5 cases)
DEFER = object()       # the filing's reporting currency is not known to the caller: a bare sign is left to the backend


@dataclass(frozen=True)
class PrintedNumber:
    number: Decimal       # signed
    decimals: int
    percent: bool


def printed_number(text: str | None) -> PrintedNumber | None:
    """The number a printed text shows, or None for a dash or a text that is no number."""
    s = _SPACES.sub("", text or "")
    if not s or s in _DASHES:
        return None
    for symbol in "$€£¥":
        s = s.replace(symbol, "")
    negative = percent = False
    if len(s) >= 2 and s[0] == "(" and s[-1] == ")":
        negative, s = True, s[1:-1]
    if s.endswith("%"):
        percent, s = True, s[:-1]
    if s[:1] in ("-", "−"):
        negative, s = True, s[1:]
    if _US.match(s):
        digits = s.replace(",", "")
    elif _EU.match(s):
        digits = s.replace(".", "").replace(",", ".")
    else:
        return None
    decimals = len(digits.split(".")[1]) if "." in digits else 0
    try:
        number = Decimal(digits)
    except InvalidOperation:
        return None
    return PrintedNumber(-number if negative else number, decimals, percent)


# Inline XBRL transforms whose dash (or empty text) denotes zero, by their local names (ixt, ixt-sec).
ZERO_DASH_FORMATS = frozenset({"fixed-zero", "zerodash", "numdash", "num-dash"})


def zero_dash(e: dict) -> bool:
    """An `xbrl` record whose `ix.format` is a zero-dash transform printing a lone dash: by the Inline XBRL
    specification its value is 0. Only XBRL; a dash anywhere else stays no number."""
    if e.get("kind") != "xbrl":
        return False
    fmt = str((((e.get("locator") or {}).get("ix")) or {}).get("format") or "")
    text = _SPACES.sub("", e.get("printed_text") or "")
    return fmt.rsplit(":", 1)[-1].lower() in ZERO_DASH_FORMATS and (text in _DASHES or text == "")


def _words(e: dict) -> list[str]:
    return _WORDS.findall(" ".join(str(e.get(k) or "") for k in ("scale_text", "unit_text")).lower())


def _percent(e: dict, printed: PrintedNumber) -> bool:
    words = " ".join(str(e.get(k) or "") for k in ("scale_text", "unit_text")).lower()
    return printed.percent or "%" in words or "percent" in _words(e)


def printed_scale(e: dict) -> int | None:
    """The power of ten the number is printed in; None when the words name two scales."""
    if e.get("kind") == "xbrl":
        scale = ((e.get("locator") or {}).get("ix") or {}).get("scale")
        try:
            return int(str(scale)) if scale is not None and re.fullmatch(r"-?\d+", str(scale)) else 0
        except ValueError:
            return 0
    found = {_SCALES[w] for w in _words(e) if w in _SCALES}
    if len(found) > 1:
        return None
    return found.pop() if found else 0


def printed_value_problem(e: dict, value, unit: str, currency=UNCHECKED, filing_currency=DEFER) -> str | None:
    """None when the record prints `value` (an observation's value in `unit`) at its printed scale, rounding and sign
    (section 5), and, given the observation's `currency` (None for none), establishes its measure and currency (section
    8.3, `measure_problem`)."""
    problem = _value_problem(e, value, unit)
    if problem is None and currency is not UNCHECKED:
        return measure_problem(e, unit, currency, filing_currency)
    return problem


def _value_problem(e: dict, value, unit: str) -> str | None:
    kind = e.get("kind")
    if kind not in KINDS:
        return None
    printed = printed_number(e.get("printed_text"))
    message = f"evidence {kind} prints {e.get('printed_text')} which is not {value} at the printed scale"
    if printed is None and zero_dash(e):
        printed = PrintedNumber(Decimal(0), 0, False)   # an Inline XBRL zero-dash transform: the dash denotes 0
    if printed is None:
        return None if e.get("completeness") == "partial" else message
    number = printed.number
    ix = (e.get("locator") or {}).get("ix") or {}
    if kind == "xbrl" and ix.get("sign") == "-" and number > 0:
        number = -number  # Inline XBRL sign="-": the displayed figure is the value's magnitude (one negation, not two)
    target = Decimal(str(value))
    if _percent(e, printed):
        if unit != "percent":
            return message
        scale = 0
    else:
        scale = printed_scale(e)
        if scale is None:
            return message
    shown = (target / (Decimal(10) ** scale)).quantize(Decimal(1).scaleb(-printed.decimals), rounding=ROUND_HALF_UP)
    return None if shown == number else message


# --- currency and measure (contract v2 section 8.3) ----------------------------------------------------------------------

# Unambiguous symbols, most specific first (a prefixed dollar before the bare sign it contains).
_PREFIXED = re.compile(r"(?<![A-Za-z])(NT|R|CA|C|AU|A|HK|S|US)\$")
_PREFIXED_CODES = {"NT": "TWD", "R": "BRL", "CA": "CAD", "C": "CAD", "AU": "AUD", "A": "AUD", "HK": "HKD", "S": "SGD",
                   "US": "USD"}
_SYMBOLS = {"€": "EUR", "£": "GBP", "₩": "KRW"}
_RMB = re.compile(r"(?<![A-Za-z])RMB(?![A-Za-z])|CN¥")
ISO_CODES = frozenset("USD EUR GBP JPY CNY TWD KRW HKD SGD CAD AUD NZD CHF SEK NOK DKK ISK BRL MXN ARS CLP COP PEN INR IDR "
                      "ILS ZAR RUB TRY PLN CZK HUF RON THB MYR PHP VND SAR AED QAR KWD EGP NGN KES PKR".split())
_ISO = re.compile(r"(?<![A-Za-z])([A-Z]{3})(?![A-Za-z])")
# The currencies a bare sign is printed for: `$` for the dollars and pesos, `¥` for the yen and the yuan.
SIGN_CURRENCIES = {"$": frozenset("USD CAD AUD NZD HKD SGD TWD MXN ARS CLP COP".split()), "¥": frozenset({"JPY", "CNY"})}
_BPS = re.compile(r"\bbps\b|\bbasis points?\b")


@dataclass(frozen=True)
class Markers:
    """What a record's printed text, unit and scale words say about its currency and measure."""
    currencies: frozenset      # ISO codes established by an ISO code or an unambiguous symbol
    signs: frozenset           # bare "$" or "¥"
    percent: bool
    basis_points: bool


def markers(e: dict) -> Markers:
    """The currency and measure markers of a record (`xbrl`: its resolved unit; the others: printed text, unit and scale
    words)."""
    texts = " ".join(str(e.get(k) or "") for k in ("printed_text", "unit_text", "scale_text"))
    lower = texts.lower()
    percent = "%" in texts or "percent" in _WORDS.findall(lower)
    bps = _BPS.search(lower) is not None
    if e.get("kind") == "xbrl":
        unit = str((e.get("locator") or {}).get("unit") or "")
        code = unit.split(":", 1)[1].upper() if unit.lower().startswith("iso4217:") else None
        return Markers(frozenset({code} if code else ()), frozenset(), percent, bps)
    found: set[str] = set()
    rest = texts
    for pattern, codes in ((_PREFIXED, _PREFIXED_CODES), (_RMB, None)):
        for match in pattern.finditer(rest):
            found.add(codes[match.group(1)] if codes else "CNY")
        rest = pattern.sub(" ", rest)
    found |= {code for symbol, code in _SYMBOLS.items() if symbol in rest}
    found |= {code for code in _ISO.findall(rest) if code in ISO_CODES}
    signs = {sign for sign in SIGN_CURRENCIES if sign in rest}
    return Markers(frozenset(found), frozenset(signs), percent, bps)


def measure_problem(e: dict, unit: str, currency: str | None, filing_currency=DEFER) -> str | None:
    """None when the record establishes the observation's measure and currency (contract v2 section 8.3); otherwise why
    not. `filing_currency` is the reporting currency of the filing the record cites (`business_kpi_filings.currency` for
    its accession; None when the filing has none), or `DEFER` when the caller does not know it: a bare sign is then left
    to the backend, which decides it from the record's accession. No conversion is ever applied."""
    kind = e.get("kind")
    if kind not in KINDS:
        return None
    found = markers(e)
    named = sorted(found.currencies | found.signs)
    if found.basis_points and unit != "ratio":
        return f"evidence {kind} prints basis points for a {unit} observation"
    if unit == "percent" and not found.percent:
        return f"evidence {kind} prints no percent marker for a percent observation"
    if unit in ("count", "ratio") and named:
        return f"evidence {kind} carries a currency marker ({', '.join(named)}) for a {unit} observation"
    if unit == "currency" and (found.percent or found.basis_points):
        return f"evidence {kind} prints a percent or basis-point marker for a currency observation"
    if unit != "currency" or not currency:
        return None
    if len(found.currencies) > 1 or len(found.signs) > 1:
        return f"evidence {kind} names more than one currency ({', '.join(named)})"
    if found.currencies:
        (code,) = found.currencies
        if found.signs and code not in SIGN_CURRENCIES[next(iter(found.signs))]:
            return f"evidence {kind} names more than one currency ({', '.join(named)})"
        return None if code == currency else f"evidence {kind} establishes {code}, not {currency}"
    if not found.signs:
        return f"evidence {kind} establishes no currency for {currency}"
    (sign,) = found.signs
    if filing_currency is DEFER:
        return None
    if filing_currency != currency or currency not in SIGN_CURRENCIES[sign]:
        return (f"evidence {kind} prints a bare {sign}, which the filing's reporting currency "
                f"({filing_currency or 'unknown'}) does not make {currency}")
    return None
