"""Tables whose columns carry no date, read by the period's fiscal label (owner/fiscal_headers.py), in three layouts:

- The title names the period and the header only the measures: IFF's release prints "Full year 2025 Segment Summary" and
  "Fourth Quarter 2025 Segment Summary" over "Reported (GAAP) Sales | Comparable Currency Neutral (Non-GAAP) Sales".
- The period is a header row of its own over the measures: Stanley Black & Decker's release prints "THIRD QUARTER 2026", then
  "GAAP Revenue Growth | Less: Currency | Non-GAAP Organic Growth".
- An annual report heads its columns with years alone: IFF's 10-K prints "2025 | 2024 | 2023" over its sales in the United
  States, where every table is the year's unless it says otherwise. A comparison may stand beside them ("2025 vs. 2024", PPL).

Used only where the header's own dates and captions gave no column (owner/resolve.py)."""
from __future__ import annotations

import re

from ..documents.document import Table, clean

_TITLE = re.compile(r"\b(?:(first|second|third|fourth) quarter|Q([1-4])|(?:full|fiscal)[- ]year)(?: of)?(?: fiscal)?(?: year)?,? "
                    r"((?:19|20)\d{2})\b", re.I)
_ORDINALS = ("first", "second", "third", "fourth")
_YEAR_ONLY = re.compile(r"(?:19|20)\d{2}")
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_COMPARED = re.compile(r"(?:change )?(?:19|20)\d{2} (?:vs?\.?|versus) (?:19|20)\d{2}", re.I)
_PART_OF_YEAR = re.compile(r"\bquarter(?:s|ly)?\b|\bQ[1-4]\b|\b(?:three|six|nine)[- ]months?\b|year[- ]to[- ]date", re.I)


def _titled_period(text: str) -> tuple[str, str] | None:
    """The one fiscal period a title names: ("2025", "Q4"), ("2025", "FY"); None for a title naming none or two."""
    found = {(year, f"Q{_ORDINALS.index(word.lower()) + 1}" if word else f"Q{number}" if number else "FY")
             for word, number, year in _TITLE.findall(text)}
    return found.pop() if len(found) == 1 else None


def _header(table: Table, row: int) -> list[list[str]]:
    """The rows over the table's first label."""
    first = next((index for index, cells in enumerate(table.rows[:row + 1]) if cells and clean(cells[0])), 0)
    return table.rows[:first]


def _title_row(header: list[list[str]]) -> tuple[int, tuple[str, str]] | None:
    """The header's one row that says nothing but a fiscal period ("THIRD QUARTER 2026"), and that period; None where no row
    does, two do, or another row names a span of its own."""
    texts = [{clean(cell) for cell in cells if clean(cell or "")} for cells in header]
    titles = [(index, period) for index, row in enumerate(texts)
              if len(row) == 1 and _TITLE.fullmatch(text := next(iter(row))) and (period := _titled_period(text))]
    if len(titles) != 1 or any(_PART_OF_YEAR.search(text) for index, row in enumerate(texts) if index != titles[0][0]
                               for text in row):
        return None
    return titles[0]


def _named_columns(header: list[list[str]], pattern: re.Pattern) -> list[int]:
    """The columns whose own cells in the header match; none when one holds a year."""
    texts: dict[int, str] = {}
    for cells in header:
        for col, cell in enumerate(cells):
            if text := clean(cell or ""):
                texts[col] = f"{texts[col]} {text}" if col in texts else text
    if any(_YEAR.search(text) for text in texts.values()):
        return []
    return [col for col, text in texts.items() if pattern.search(text)]


def _year_columns(table: Table, row: int, year: str) -> list[int]:
    """The columns `year` heads in the nearest row over `row` whose cells, its label apart, are years alone, or two years or
    more and comparisons of years."""
    for cells in reversed(table.rows[:row]):
        texts = {col: text for col, cell in enumerate(cells[1:], 1) if (text := clean(cell or ""))}
        years = [text for text in texts.values() if _YEAR_ONLY.fullmatch(text)]
        if years and (len(years) == len(texts) or len(years) > 1 and all(
                _YEAR_ONLY.fullmatch(text) or _COMPARED.fullmatch(text) for text in texts.values())):
            return [col for col, text in texts.items() if text == year]
    return []


def labelled_columns(table: Table, row: int, duration: str, source, label: tuple[str, str] | None,
                     columns: dict[int, tuple[list, str | None, str]], anchor: re.Pattern) -> list[int]:
    """The column of the period `label` names; [] where neither layout holds or more than one column answers. `columns`
    are the header's own readings (dates, duration, text) and `anchor` the source's, whose match nearest the table is its
    title."""
    if label is None or any(dates for dates, _, _ in columns.values()):
        return []
    header = _header(table, row)
    if source.column_header and source.unit == "percent" and not source.instant and (title := _title_row(header)):
        named = _named_columns(header[:title[0]] + header[title[0] + 1:], re.compile(source.column_header, re.I))
        return named if title[1] == label and len(named) == 1 else []
    if any(span for _, span, _ in columns.values()):
        return []
    found: list[int] = []
    if source.column_header:
        titles = [match.group(0) for match in anchor.finditer(clean(table.context[-400:]))]
        if source.unit == "percent" and not source.instant and titles and _titled_period(titles[-1]) == label:
            found = _named_columns(header, re.compile(source.column_header, re.I))
    elif table.annual and duration == "fy" and label[1] == "FY" and not _PART_OF_YEAR.search(clean(table.context[-300:])) \
            and not any(_PART_OF_YEAR.search(clean(cell or "")) for cells in table.rows[:row] for cell in cells):
        found = _year_columns(table, row, label[0])
    return found if len(found) == 1 else []
