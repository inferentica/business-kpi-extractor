"""What a source's own words say it measures: the per-share and share-count row labels (every table source is checked
against them), and a member fact's concept against its line, checked where a source is found anew (owner/derive.py's XBRL
candidates).

A source already stored is not re-judged by it: the filer's member and concept names for a stored line vary too much
(a regression over 157 owner stocks held 200 right figures when it was applied to stored sources)."""
from __future__ import annotations

import re

ZERO = "it gives a dash or zero, which proves nothing"  # a problem of a line's cell (owner/validate.py)
# A row's label that is a figure per share, or a count of shares.
PER_SHARE = re.compile(r"\bper\s+(?:basic\s+|diluted\s+)?(?:common\s+|ordinary\s+|weighted[- ]average\s+)?(?:share|ADS|ADR|unit(?:holder)?)s?\b"
                       r"|\bEPS\b|\bearnings per\b|/\s*share\b|\bper[- ]share\b", re.I)
SHARE_COUNT = re.compile(r"\bweighted[- ]average\b[^()]*\bshares?\b|\bshares?\s+(?:outstanding|used|issued|repurchased|"
                         r"bought back)\b|\b(?:number of|diluted|basic|common|ordinary)\s+shares?\b|\bshare count\b"
                         r"|\bshares?\s+(?:for|in)\s+(?:basic|diluted)\b", re.I)

# A concept that is no measure of a part's size: costs, taxes, OCI/hedge reclassifications (a cost's name wins: CostOfRevenue is no revenue).
_NOT_A_MEASURE = re.compile(r"^(?:CostOf|IncomeTax|Tax)|Expenses?$|Costs?$|Cost[A-Z]|Payments?To|Proceeds|Assets?$|Liabilit"
                            r"|Deferred|Receivable|Payable|Allowance|Depreciation|Amortization|Remediation|Expenditure"
                            r"|OtherComprehensiveIncome|ComprehensiveIncome|CashFlowHedge|Reclassification", re.I)
# What a part's size is measured as: revenue, income, earnings, a share or ratio.
_MEASURE = re.compile(r"Revenue|Sales|Income|Profit|Earnings|Ebit|Margin|Percent|Ratio|Rate|Growth|Volume|Units|Quantity"
                      r"|Customers|Count|Number|Subscribers|Members|Backlog|Bookings", re.I)


def concept_problem(line: dict, source) -> str | None:
    """A member fact's concept against its line: it shares a word with the line (label, key, group), or is a measure of a
    part's size (revenue, income, a ratio, a count) and no cost, tax, asset or expenditure. ED's segment revenue lines
    found `SegmentExpenditureAdditionToLongLivedAssets`, AFUDC and `EnvironmentalRemediationExpense` facts equal to
    them; CECONY Gas's revenue on `OilAndGasPurchasedMember` is still revenue, whatever the member is called."""
    from .validate import _line_text, _split_camel, affinity, specific
    concept = " ".join(_split_camel(c) for c in source.concepts)
    label, group = _line_text(line), str(line.get("group_label") or "")
    if affinity(label, concept, group, line.get("kpi_key") or ""):
        return None
    # The group names the measure too ("Segment Adjusted EBITDA" over lines named for their segments).
    if specific(group) and specific(concept) and affinity(group, concept):
        return None
    names = " ".join(source.concepts)
    if _MEASURE.search(names) and not _NOT_A_MEASURE.search(names):
        return None
    return f"its fact {' / '.join(source.concepts)} is not the measure of the line {label!r}"


# Explicit cents unit declarations: "(cents)", "(in cents)", "(cents/W)", "(cents per watt)", "in cents", "cents/W", "¢".
CENTS_UNIT = re.compile(
    r"(?:\(\s*(?:in\s+)?cents?(?:\s*(?:per\s+|/\s*)[^()]*)?\s*\)"
    r"|\bin\s+cents\b"
    r"|\bcents?\s*/\s*[a-z]+"
    r"|\bcents?\s+per\s+[a-z]+"
    r"|¢)",
    re.I,
)
# Unit words that state a scale: production in billions of cubic feet, millions of barrels of oil equivalent, or cents.
UNIT_SCALES = [
    (re.compile(r"\b(?:bcf[ed]?|bcfe/?d|bbtu(?:/d)?|billion cubic feet)\b", re.I), 1e9),
    (re.compile(r"\b(?:mmboe(?:/?d)?|mmbbls?(?:/?d)?|mmcf[ed]?(?:/?d)?|mmcfe/?d|mmbtu|mmtons?|million (?:tons|tonnes|barrels|"
                r"units|ounces|cubic feet))\b", re.I), 1e6),
    (re.compile(r"\b(?:mboe[d]?(?:/?d)?|mbbls?(?:/?d)?|mbd|mbpd|mcf[ed]?(?:/?d)?|mbtu|kbbl|kboe|kbd|thousand (?:tons|tonnes|"
                r"barrels|units|ounces))\b|\b000s?\b|\(000\)", re.I), 1e3),
    (CENTS_UNIT, 0.01),
]
_MONEY_UNITS = frozenset({"usd", "eur", "gbp", "jpy"})


def xbrl_unit_problem(line: dict, fact_unit: str | None) -> str | None:
    """Whether an XBRL fact's `unit_ref` is incompatible with the line's stored unit."""
    unit = (fact_unit or "").lower()
    if not unit:
        return None
    line_unit = (line.get("unit") or "currency").lower()
    if line_unit == "currency" and unit in ("shares", "pure"):
        return f"a money line read from a {unit} fact"
    if line_unit == "count" and unit in _MONEY_UNITS:
        return f"a count line read from a {unit} fact"
    if line_unit == "percent" and unit in (_MONEY_UNITS | {"shares"}):
        return f"a percent line read from a {unit} fact"
    return None


def cents_stated(table, index: int, col: int) -> bool:
    """Whether the row label, its column header, its unit column, or the cell itself explicitly states cents."""
    from ..rules.table import _heading
    from .resolve import _first_data_row
    row = table.rows[index] if 0 <= index < len(table.rows) else []
    label = " ".join(row[:1])
    first = _first_data_row(table)
    header = " ".join(_heading(cells, col) for cells in table.rows[:first] if col < len(cells))
    header += " " + " ".join(cells[0] for cells in table.rows[:min(first, index)] if cells)
    units = " ".join(cell for cell in row[1:] if cell and not re.search(r"\d", cell))
    cell = table.cell(index, col) or ""
    return any(CENTS_UNIT.search(text) for text in (label, header, units, cell))
