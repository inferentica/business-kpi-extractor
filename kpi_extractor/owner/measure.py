"""A member fact's concept against its line (owner/validate.py's name check for facts on members)."""
from __future__ import annotations

import re

# What a concept measures, from its name: the families a line's own words can state.
_CONCEPT_COST = re.compile(r"Cost|Expense|Purchase|Deferred|Receivable|Payable|Liabilit|Tax|Depreciation|Amortization", re.I)
_CONCEPT_FAMILIES = [
    ("income", re.compile(r"IncomeLoss|ProfitLoss|OperatingIncome|NetIncome|Earnings|Profit|Margin|Income", re.I)),
    ("revenue", re.compile(r"Revenue|Sales", re.I)),
]
_LINE_FAMILIES = [
    ("income", re.compile(r"\b(?:income|profit|earnings|margin|ebitda|ebit|loss)\b", re.I)),
    ("revenue", re.compile(r"\b(?:revenues?|sales|bookings|net sales)\b|revenue_breakdown", re.I)),
]


def _family(text: str, families, concept: bool) -> str | None:
    if concept and _CONCEPT_COST.search(text) and not re.search(r"Revenue", text):
        return None
    return next((name for name, pattern in families if pattern.search(text)), None)


def concept_problem(line: dict, source) -> str | None:
    """A member fact's concept against its line: the concept shares a word with the line (label, key, group), or both are
    the same measure, a revenue concept for a revenue line, an income concept for an income line, whatever member the
    filer tagged the part with (ED's CECONY Gas revenue is on OilAndGasPurchasedMember, still its gas revenue). A line
    that states no measure takes a revenue or income concept; any other concept (capital expenditure, AFUDC, a cost)
    must share a word with the line."""
    from .validate import _line_text, _split_camel, affinity, specific
    concept = " ".join(_split_camel(c) for c in source.concepts)
    label, group = _line_text(line), str(line.get("group_label") or "")
    if affinity(label, concept, group, line.get("kpi_key") or ""):
        return None
    # The group names the measure too ("Segment Adjusted EBITDA" over lines named for their segments).
    if specific(group) and specific(concept) and affinity(group, concept):
        return None
    # The family the line states: its label, else its group's label, else the kind of group.
    line_family = next((family for text in (label, group, str(line.get("group_kind") or ""))
                        if (family := _family(text, _LINE_FAMILIES, False))), None)
    concept_family = _family(" ".join(source.concepts), _CONCEPT_FAMILIES, True)
    if concept_family and line_family in (None, concept_family):
        # A line that states no measure ("Corporate and All Other") takes a revenue or income concept, never another.
        return None
    return f"its fact {' / '.join(source.concepts)} is not the measure of the line {label!r}"
