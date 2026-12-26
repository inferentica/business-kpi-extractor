"""The heading a release's sentence stands under, for a rule with `period_heading`.

Builders FirstSource's Q4 release says "Single Family declined 15.4%" under "Fourth Quarter 2025 Financial Performance
Highlights" and "Single Family declined 9.0%" under "Full-Year 2025 Financial Performance Highlights": the sentences are
alike, only the heading tells the quarter's from the year's. A heading is a period in title case with its year ("Third
Quarter 2026", "Full-Year 2025", "Fiscal Year 2025", "2026 Full Year"); prose ("our fourth quarter and full year results")
is not one. The nearest one above the sentence counts, whatever it names: one naming two periods ("Fourth Quarter and
Full-Year 2025 Results") or no year answers for none, so the sentence under it is not read. In "Full Year 2022 Compared to
Full Year 2021" the first period is the heading's."""
from __future__ import annotations

import re

from ..documents.document import Document

_ORDINALS = {"First": "Q1", "Second": "Q2", "Third": "Q3", "Fourth": "Q4"}
_QUARTER, _WHOLE = r"(?:First|Second|Third|Fourth) Quarter", r"(?:Full|Fiscal)[- ]Year"
_PERIOD = rf"(?:(?:{_QUARTER}|{_WHOLE})(?: of)?(?: (?:Fiscal )?(?:19|20)\d{{2}})?|(?:19|20)\d{{2}} (?:{_QUARTER}|{_WHOLE}))"
_HEADING = re.compile(rf"\b{_PERIOD}(?:(?:,? and|,| &|,? [Cc]ompared (?:[Tt]o|[Ww]ith)| [Vv](?:s\.?|ersus))(?: Record)? {_PERIOD})*(?!\w)")


def _named(heading: str) -> tuple[str, str] | None:
    """The (fiscal year, period) a heading names; None where it names two periods or no year."""
    first = re.split(r",? compared (?:to|with) | v(?:s\.?|ersus) ", heading, flags=re.I)[0]
    periods = re.findall(rf"{_QUARTER}|{_WHOLE}", first)
    years = re.findall(r"(?:19|20)\d{2}", first)
    if len(periods) != 1 or len(years) != 1:
        return None
    return years[0], _ORDINALS.get(periods[0].split()[0], "FY")


def period_over(document: Document, block_id: str, at: int) -> tuple[str, str] | None:
    """The (fiscal year, period) of the nearest heading above position `at` of the block; None without one, or where it
    does not name one period. Only paragraphs are searched, in the document's order."""
    if block_id not in document.blocks:
        return None         # a sentence in a one-cell table: its place among the paragraphs is not known
    ids = list(document.blocks)
    for index in range(ids.index(block_id), -1, -1):
        text = document.blocks[ids[index]].text
        found = list(_HEADING.finditer(text[:at] if ids[index] == block_id else text))
        if found:
            return _named(found[-1].group(0))
    return None
