"""Tables dated only by the sentence that introduces them: West Pharmaceutical's release prints "The following table presents
net sales ... by market group, for the three months ended September 30, 2026 and 2025:" and then one block per market, each
headed "Biologics | 2026 | 2025 | Change | Percentage Change". The sentence must end where the table begins, so a sentence
about the table before it never dates this one. IDEX's 10-K heads such a table "Domestic | International" with no year at
all: a sentence of one year dates every column, and `column_header` names the one read. Used only where the header's own dates and captions gave no column
(owner/resolve.py)."""
from __future__ import annotations

import re
from datetime import date

from ..documents.document import Table, clean

_SENTENCE = re.compile(r"\bfor the ((?:[a-z]+|\d{1,2})(?:[- ][a-z]+){0,2} ended) ([A-Z][a-z]{2,8}\.? \d{1,2}), ((?:19|20)\d{2})"
                       r"(?:,? (?:and|compared (?:to|with)) (?:[A-Z][a-z]{2,8}\.? \d{1,2}, )?((?:19|20)\d{2}))?,?"
                       r"\s*(?:\([^()]*\))?\s*[:.]?\s*$")
_YEAR = re.compile(r"(?:19|20)\d{2}")


def _block_header(table: Table, row: int) -> dict[int, str]:
    """The cells of the nearest row above `row` whose only figures are years: "Biologics | 2026 | 2025 | Change"."""
    for cells in reversed(table.rows[:row]):
        texts = {col: text for col, cell in enumerate(cells[1:], 1) if (text := clean(cell or ""))}
        if any(_YEAR.fullmatch(text) for text in texts.values()) \
                and all(_YEAR.fullmatch(text) or not re.search(r"\d", text) for text in texts.values()):
            return texts
    return {}


def _undated_header(table: Table) -> dict[int, str]:
    """The column names of a table headed by one row of words, no figure or date in it: "| Domestic | International"."""
    first = next((index for index, cells in enumerate(table.rows) if any(re.search(r"\d", cell or "") for cell in cells)), 0)
    named = [cells for cells in table.rows[:first] if any(clean(cell or "") for cell in cells[1:])]
    return {col: text for col, cell in enumerate(named[0][1:], 1) if (text := clean(cell or ""))} if len(named) == 1 else {}


def sentence_columns(table: Table, row: int, end: date, duration: str, source, dates_of, duration_of) -> list[int]:
    """The column of the period in the block over `row`, dated by the sentence; [] where the sentence names another period or
    span, or the header leaves the column open. A percent column named by `column_header` is the change to the sentence's own
    year from the one before, so it answers for that year alone."""
    sentence = _SENTENCE.search(clean(table.context[-400:]))
    if sentence is None or source.instant or duration_of(sentence.group(1)) != duration:
        return []
    _, day, latest, before = sentence.groups()
    year = next((named for named in (latest, before) if named
                 and any(abs((found - end).days) <= 6 for found in dates_of(f"{day}, {named}"))), None)
    header = _block_header(table, row)
    # A change from one year "compared to" the one before is the later one's: "Financial Volume | Price and Sales Mix" (Molson Coors).
    dated = before is None or source.unit == "percent" and " compared " in sentence.group(0) and year == latest \
        and before == str(int(latest) - 1)
    if not header and year is not None and dated and source.column_header:
        names = _undated_header(table)
        found = [col for col, text in names.items() if re.search(source.column_header, text, re.I)]
        return found if len(found) == 1 and not any(duration_of(text) for text in names.values()) else []
    years = [text for text in header.values() if _YEAR.fullmatch(text)]
    if year is None or len(set(years)) != len(years) or not set(years) <= {latest, before} \
            or any(duration_of(text) for text in header.values()):
        return []
    if source.unit != "percent":
        found = [col for col, text in header.items() if text == year]
    elif source.column_header and year == latest and years == [latest, str(int(latest) - 1)]:
        found = [col for col, text in header.items() if not _YEAR.fullmatch(text) and re.search(source.column_header, text, re.I)]
    else:
        found = []
    return found if len(found) == 1 else []
