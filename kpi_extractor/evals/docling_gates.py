"""The cell-level verification the Docling evaluation applies to a candidate, one function for every path.

A figure is verified only when one scalar printed value is read alike by two *independent OCR families* with no
family disagreeing, its column header names exactly the sought period, and the printed unit and scale of its table
are legible and match what is sought. Docling's RapidOCR and Quotiva's RapidOCR are one family: their readings count
once, and when they differ the family has no reading. Nothing here picks a reading by how plausible it looks, takes a
majority across one family, or infers a missing unit, scale or period. Recovered readings go through this same
function as the original ones (evals/recovery.py), so a recovery never has a looser bar.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .ocr_score import figures

FAMILY_OF = {"deepseek": "deepseek", "rapidocr": "rapidocr", "docling": "rapidocr", "rapidocr_x2": "rapidocr"}
SCALES = {"thousand": 1e3, "million": 1e6, "billion": 1e9}
_SCALE_WORDS = re.compile(r"(?i)\b(thousands?|millions?|billions?|mn|mm|bn|bi)\b|'000|\b[kmb]\b(?![a-z])|(?<=[$\w])\s?([MB])\b")
_MARK = re.compile(r"R\$|NT\$|US\$|HK\$|\$|€|£|¥")
_QUARTER = re.compile(r"(?i)(?<![\d.])([1-4])\s?q\s*'?\s*(\d{4}|\d{2})(?!\d)|(?<![A-Za-z\d])q\s?([1-4])\s*[/\-']?\s*(\d{4}|\d{2})(?!\d)")
_ORD_QUARTER = re.compile(r"(?i)\b(first|second|third|fourth) quarter\b")
_NINE = re.compile(r"(?i)\b9\s?m\s?'?(\d{4}|\d{2})(?!\d)|\b(?:first )?nine months\b|\b9\s?m(?:ths?|onths)\b")
_HALF = re.compile(r"(?i)\b([12])\s?h\s?'?(\d{4}|\d{2})(?!\d)|\bh([12])\s?'?(\d{4}|\d{2})(?!\d)")
_FY = re.compile(r"(?i)\bfy\s?/?\s?'?(\d{4}|\d{2})(?!\d)")
_YEAR = re.compile(r"(?<![\d.,/])(20\d{2})(?![\d])")
_ORDINAL = {"first": 1, "second": 2, "third": 3, "fourth": 4}


@dataclass(frozen=True)
class Reading:
    family: str                 # "deepseek" | "rapidocr" (Docling's and Quotiva's RapidOCR are both "rapidocr")
    reader: str                 # who exactly: "deepseek-layout", "rapidocr-x2", "docling"
    text: str | None            # the cell as that reader printed it; None when it read nothing there


@dataclass(frozen=True)
class CellCase:
    readings: tuple[Reading, ...]
    column_header: tuple[str, ...]
    unit_text: str = ""                     # the table's own printed unit words, as read ("R$ Million")
    context_text: tuple[str, ...] = ()      # headings found outside the table
    expected_period: str | None = None      # the period being sought
    expected_currency: str | None = None    # "BRL", "TWD", "USD", None for a figure with no currency
    expected_scale: str | None = None       # "thousand" | "million" | "billion" | None
    extra_words: tuple[str, ...] = ()       # words that must be printed for a non-currency unit ("tonnes")
    scalar_cell: str | None = None          # the located cell's whole text (the merged-cell check)
    # More readings of the same header, unit declaration and row label, each tagged with who read it (recovery adds them).
    # Every reading given must satisfy the same test as the first: one that fails is a disagreement, never ignored.
    header_readings: tuple[tuple[str, tuple[str, ...]], ...] = ()
    unit_readings: tuple[tuple[str, str], ...] = ()
    row_readings: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Verdict:
    verified: bool
    reasons: tuple[str, ...]
    figure: tuple | None = None
    families: dict = field(default_factory=dict)


def one_figure(text: str | None) -> tuple | None:
    found = figures(text or "")
    return found[0] if len(found) == 1 else None


def parse_period(text: str) -> tuple | None:
    """A period label as (kind, index, year): ('Q', 3, 2026), ('9M', None, 2026), ('H', 1, 2026), ('FY', None, 2025).
    A label whose year is glued to other digits ("Q2/20261") names nothing."""
    year = lambda raw: int(raw) + (2000 if len(raw) == 2 else 0)  # noqa: E731
    if m := _QUARTER.search(text):
        return ("Q", int(m.group(1) or m.group(3)), year(m.group(2) or m.group(4)))
    if m := _ORD_QUARTER.search(text):
        years = _YEAR.findall(text)
        return ("Q", _ORDINAL[m.group(1).lower()], int(years[0])) if len(set(years)) == 1 else None
    if m := _NINE.search(text):
        raw = m.group(1) or next(iter(_YEAR.findall(text)), None)
        return ("9M", None, year(raw)) if raw else None
    if m := _HALF.search(text):
        return ("H", int(m.group(1) or m.group(3)), year(m.group(2) or m.group(4)))
    if m := _FY.search(text):
        return ("FY", None, year(m.group(1)))
    return None


def _header_period(levels: tuple[str, ...], context: tuple[str, ...]) -> tuple | None:
    header = " ".join(levels)
    period = parse_period(header)
    if period is None and not re.search(r"\d|quarter|months|year", header, re.I):
        period = next((p for p in (parse_period(t) for t in context) if p), None)   # a heading names it, the header is silent
    return period


def _period_problem(case: CellCase) -> str | None:
    expected = parse_period(case.expected_period or "") if case.expected_period else None
    for levels in (case.column_header, *(h for _who, h in case.header_readings)):
        period = _header_period(levels, case.context_text)
        if period is None:
            return "period_header_unreadable"
        if case.expected_period and period != expected:
            return "period_mismatch"
    return None


def _row_problem(case: CellCase) -> str | None:
    labels = [re.sub(r"[^a-z0-9]", "", text.lower()) for _who, text in case.row_readings]
    return "row_unmatched" if len(set(labels)) > 1 else None


def _unit_problem(case: CellCase) -> str | None:
    for _who, reading in case.unit_readings:         # every other reading of the declaration must state the same unit
        problem = _unit_problem_of(case, reading)
        if problem:
            return problem
    return _unit_problem_of(case, case.unit_text)


def _unit_problem_of(case: CellCase, unit_text: str) -> str | None:
    from ..documents.document import _DECLARED_CURRENCIES      # the shared currency words; loaded only here (it needs lxml)

    text = " ".join((unit_text, *case.context_text))
    if case.expected_currency:
        found = {code for pattern, code in _DECLARED_CURRENCIES if pattern.search(unit_text)}
        if _MARK.search(unit_text) and not found:
            marks = set(_MARK.findall(unit_text))
            found = {"BRL"} if "R$" in marks else {"TWD"} if "NT$" in marks else {"USD"} if marks & {"US$", "$"} else \
                {"HKD"} if "HK$" in marks else {"EUR"} if "€" in marks else {"GBP"} if "£" in marks else {"JPY"}
        if not found:
            return "unit_unverified"
        if found != {case.expected_currency}:
            return "unit_conflict"
    if case.expected_scale:
        words = {w.lower() for w in re.findall(r"(?i)thousands?|millions?|billions?|mn|mm|bn|'000", text)} | \
            ({"m"} if re.search(r"\$\s?M\b|\bM\)", text) else set())
        have = {"thousand" for w in words if w.startswith("thousand") or w == "'000"} | {"million" for w in words if w.startswith("million") or w in ("mn", "mm", "m")} \
            | {"billion" for w in words if w.startswith("billion") or w == "bn"}
        if not have:
            return "unit_unverified"
        if have != {case.expected_scale}:
            return "unit_conflict"
    for word in case.extra_words:
        if word.lower() not in text.lower():
            return "unit_unverified"
    return None


def verdict(case: CellCase) -> Verdict:
    """Verified, or the reasons a figure is held. No reading is chosen over another by how it looks."""
    reasons: list[str] = []
    if case.scalar_cell is not None and len(figures(case.scalar_cell)) != 1:
        reasons.append("not_scalar")
    per_family: dict[str, set] = {}
    for reading in case.readings:
        if reading.text is None:
            continue
        per_family.setdefault(FAMILY_OF.get(reading.family, reading.family), set()).add(one_figure(reading.text))
    consensus = {f: next(iter(v)) for f, v in per_family.items() if len(v) == 1 and None not in v}
    families = {f: ("conflict" if len(v) > 1 else next(iter(v))) for f, v in per_family.items()}
    agreed = {fig for fig in consensus.values()}
    if len(per_family) < 2:
        reasons.append("single_family")
    if len(agreed) > 1 or len(consensus) < len(per_family):
        reasons.append("digits_disagree")
    elif len(consensus) < 2 and "single_family" not in reasons:
        reasons.append("single_family")
    for problem in (_period_problem(case), _unit_problem(case), _row_problem(case)):
        if problem:
            reasons.append(problem)
    reasons = list(dict.fromkeys(reasons))
    figure = next(iter(agreed)) if len(agreed) == 1 else None
    return Verdict(not reasons, tuple(reasons), figure, families)
