"""A table of percent changes whose period is a short comparison over undated columns: Corteva prints "Q2 2026 vs. Q2 2025"
beside "Percent Change Due To:", then "Price & / Product Mix | Volume | Currency | Portfolio / Other" over two rows, and the
same block again for its next segment. The columns move between filings with the blank cells its percent signs leave, so a
column is found by its header, never by its index. Captions that spell out their dates ("Quarter Ended June 30, 2026
Compared with ...") are owner/compared_blocks.py's."""
from __future__ import annotations

import re

from ..documents.document import Table, clean

_YEAR = r"(?:19|20)\d{2}"
_QUARTER = re.compile(rf"Q([1-4]) ({_YEAR})", re.I)
_FULL_YEAR = re.compile(rf"(?:(?:Twelve Months|Full[- ]Year|Years? Ended [A-Z][a-z]+ \d{{1,2}},?) )?({_YEAR})", re.I)
_TO_DATE = re.compile(rf"(?:Six Months|Nine Months|First Half) ({_YEAR})", re.I)
_VERSUS = re.compile(r" (?:vs\.?|versus) ", re.I)
_FIGURE = re.compile(r"[\s$()%.,\d–—-]*[\d–—][\s$()%.,\d–—-]*")
_DASH = re.compile(r"[–—-]")
_ZERO = re.compile(r"0(?:\.0+)?\s*%")


def _period(text: str) -> tuple[str, str] | None:
    """The one period a side of the comparison names: ("2026", "Q2"), ("2025", "FY"), ("2026", "YTD")."""
    if match := _QUARTER.fullmatch(text):
        return match.group(2), f"Q{match.group(1)}"
    if match := _FULL_YEAR.fullmatch(text):
        return match.group(1), "FY"
    if match := _TO_DATE.fullmatch(text):
        return match.group(1), "YTD"
    return None


def versus_caption(row: list[str]) -> tuple[str, str] | None:
    """The current period of a row that opens a block: its first cell after the label compares a period with the same one
    a year earlier, and no other cell holds a digit. "2026 | 2025 | 2026 vs. 2025" heads columns and is no caption."""
    texts = list(dict.fromkeys(clean(cell) for cell in row[1:] if clean(cell)))
    sides = _VERSUS.split(texts[0]) if texts else []
    if len(sides) != 2 or any(re.search(r"\d", text) for text in texts[1:]):
        return None
    now, before = _period(sides[0]), _period(sides[1])
    if now is None or before is None or int(now[0]) - int(before[0]) != 1 or now[1] != before[1]:
        return None
    return now


def _is_data(row: list[str]) -> bool:
    return bool(row) and bool(clean(row[0])) and any(clean(cell) and _FIGURE.fullmatch(clean(cell)) for cell in row[1:])


def _names(header: list[list[str]]) -> dict[int, str]:
    """Each column's own words, read down its cells ("Price & Product Mix"). A column headed by a sign alone ("%") takes the
    words of the nearest cell to its left in the rows above it: "Organic Change %"."""
    names = {}
    for col in range(1, max((len(row) for row in header), default=0)):
        own = [clean(row[col]) for row in header if col < len(row) and clean(row[col])]
        if own and not re.search(r"[A-Za-z]", " ".join(own)):
            over = next((text for row in reversed(header) for at in range(min(col, len(row) - 1), 0, -1)
                         if re.search(r"[A-Za-z]", text := clean(row[at]))), "")
            own = [over, *own]
        if own:
            names[col] = " ".join(own)
    return names


def versus_columns(table: Table, row: int, duration: str, source, label: tuple[str, str] | None, dates_of,
                   duration_of) -> list[int] | None:
    """The column a percent source's `column_header` names, in the block whose comparison stands over `row`; none ([]) when
    that comparison is another period's. `label` is the period as the company's own calendar names it
    (owner/fiscal_headers.py). None when no such caption stands over the row, when another header row gives a date or a
    duration of its own, or when the header does not name one column: the columns are then read as any table's."""
    if source.unit != "percent" or source.instant or not source.column_header or label is None:
        return None
    start, period = next(((index, found) for index in range(row - 1, -1, -1) if (found := versus_caption(table.rows[index]))),
                         (-1, None))
    if period is None:
        return None
    first = next(index for index in range(start + 1, row + 1) if index == row or _is_data(table.rows[index]))
    above = []
    for cells in reversed(table.rows[:start]):
        if _is_data(cells):
            break
        above.append(cells)
    others = [clean(cell) for cells in [*above, *table.rows[start + 1:first]] for cell in cells if clean(cell)]
    between = [clean(cell) for cells in table.rows[first:row] for cell in cells if clean(cell)]
    if any(dates_of(text) or duration_of(text) or re.fullmatch(_YEAR, text) for text in others) \
            or any(dates_of(text) or re.fullmatch(_YEAR, text) for text in between):
        return None
    if duration not in ("quarter", "fy") or period != label:
        return []
    pattern = re.compile(source.column_header, re.I)
    named = [col for col, text in _names(table.rows[start + 1:first]).items() if pattern.search(text)]
    return named if len(named) == 1 else None


def prints_zero(table: Table, row: int, col: int) -> bool:
    """Whether a cell of such a block prints a change of nothing: "0%", or a dash with its percent sign in the same cell or
    the next ("—" | "%"). A dash alone is no figure."""
    text, after = clean(table.cell(row, col) or ""), clean(table.cell(row, col + 1) or "")
    if _ZERO.fullmatch(text):
        return True
    return bool(_DASH.fullmatch(text.removesuffix("%").strip())) and (text.endswith("%") or after == "%")
