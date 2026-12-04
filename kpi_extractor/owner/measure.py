"""What a source's own words say it measures: the per-share and share-count row labels (every table source is checked
against them), and a member fact's concept against its line, checked where a source is found anew (owner/derive.py's XBRL
candidates).

A source already stored is not re-judged by it: the filer's member and concept names for a stored line vary too much
(a regression over 157 owner stocks held 200 right figures when it was applied to stored sources)."""
from __future__ import annotations

import re

# A row's label that is a figure per share, or a count of shares.
PER_SHARE = re.compile(r"\bper\s+(?:basic\s+|diluted\s+)?(?:common\s+|ordinary\s+|weighted[- ]average\s+)?(?:share|ADS|ADR|unit(?:holder)?)s?\b"
                       r"|\bEPS\b|\bearnings per\b|/\s*share\b|\bper[- ]share\b", re.I)
SHARE_COUNT = re.compile(r"\bweighted[- ]average\b[^()]*\bshares?\b|\bshares?\s+(?:outstanding|used|issued|repurchased|"
                         r"bought back)\b|\b(?:number of|diluted|basic|common|ordinary)\s+shares?\b|\bshare count\b"
                         r"|\bshares?\s+(?:for|in)\s+(?:basic|diluted)\b", re.I)

# A concept that is no measure of a part's size: costs, taxes (a cost's name wins: CostOfRevenue is no revenue).
_NOT_A_MEASURE = re.compile(r"^(?:CostOf|IncomeTax|Tax)|Expenses?$|Costs?$|Cost[A-Z]|Payments?To|Proceeds|Assets?$|Liabilit"
                            r"|Deferred|Receivable|Payable|Allowance|Depreciation|Amortization|Remediation|Expenditure", re.I)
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
