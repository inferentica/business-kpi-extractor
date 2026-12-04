"""Printed-value consistency (contract v2 section 5): whether an evidence record's printed text can be a printing of its
observation's value. The backend's `publication.printed_value_problem` is the authority; this mirrors it word for word
and is tested on the shared cases (tests/fixtures/evidence_v2_printed/). It never makes two printings one observation."""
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


def printed_value_problem(e: dict, value, unit: str) -> str | None:
    """None when the record prints `value` (an observation's value in `unit`) at its printed scale, rounding and sign."""
    kind = e.get("kind")
    if kind not in KINDS:
        return None
    printed = printed_number(e.get("printed_text"))
    message = f"evidence {kind} prints {e.get('printed_text')} which is not {value} at the printed scale"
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
