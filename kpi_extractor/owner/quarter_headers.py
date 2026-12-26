"""Supplement columns headed by bare quarters over a blank label cell: Citizens Financial prints "3Q26 | 2Q26 | 1Q26 | 4Q25 |
3Q25" under "QUARTERLY TRENDS", then "2Q26" and "3Q25" again under "3Q26 Change", then "2026 | 2025" under "FOR THE NINE
MONTHS ENDED SEPTEMBER 30,". Only the year columns had a date, so the quarter had no column, and a year named again under
"2025 Change" had two. The periods are the row's cells up to the first that is a comparison or repeats one."""
from __future__ import annotations

import re
from datetime import date

from ..documents.document import Table, clean
from .fiscal_headers import header_label
from .period_groups import _MONTH_DAY

_YEAR = re.compile(r"(?:19|20)\d{2}")
_BARE_QUARTER = re.compile(r"(?:[1-4]Q|Q[1-4]) ?['’]?(?:(?:19|20)\d{2}|\d{2})", re.I)
_CHANGE = re.compile(r"\b(?:change|variance|increase|decrease)\b|\bvs?\.|\bversus\b", re.I)
_CHANGE_UNIT = re.compile(r"[$%]|bps|\$/bps|\$ ?/ ?%", re.I)


def _is_quarter_row(row: list[str]) -> bool:
    """A blank label, then nothing but bare quarters and years, two quarters or more."""
    cells = [text for cell in row[1:] if (text := clean(cell or ""))]
    return bool(row) and not clean(row[0] or "") and sum(bool(_BARE_QUARTER.fullmatch(text)) for text in cells) > 1 \
        and all(_BARE_QUARTER.fullmatch(text) or _YEAR.fullmatch(text) for text in cells)


def _at(row: list[str], col: int) -> str:
    return clean(row[col] or "") if col < len(row) else ""


def _periods(table: Table, at: int) -> tuple[dict[int, str], dict[int, str]]:
    """The columns of the header row `at` that are a period's own, the quarters and the years apart, each run ended by its
    first comparison: a cell under a "Change" caption, over a "$" or "%", or naming a period the run already has."""
    below = table.rows[at + 1] if at + 1 < len(table.rows) and not _at(table.rows[at + 1], 0) else []
    runs: tuple[dict[int, str], dict[int, str]] = {}, {}
    ended = [False, False]
    for col in range(1, len(table.rows[at])):
        text = _at(table.rows[at], col)
        kind = 0 if _BARE_QUARTER.fullmatch(text) else 1
        if not text or ended[kind]:
            continue
        compared = any(_CHANGE.search(_at(row, col)) for row in table.rows[:at]) or bool(_CHANGE_UNIT.fullmatch(_at(below, col)))
        if compared or text in runs[kind].values():
            ended[kind] = True
        else:
            runs[kind][col] = text
    return runs


def _caption(rows: list[list[str]], col: int, duration_of) -> str:
    """The duration caption over a year column: the nearest one at the column or to its left, in the rows above."""
    for row in reversed(rows):
        named = [text for at in range(min(col, len(row) - 1), 0, -1) if duration_of(text := _at(row, at))]
        if named:
            return named[0]
    return ""


def _heads_a_percent_beside(table: Table, row: int, at: int, col: int) -> bool:
    """Whether the period heads an amount and the percent to its right: the percent asked for is then not its own column."""
    if "%" in _at(table.rows[row], col):
        return False
    for beside in range(col + 1, len(table.rows[row])):
        if _at(table.rows[at], beside):
            return False
        if re.search(r"\d.*%", _at(table.rows[row], beside)):
            return True
    return False


def _named(table: Table, row: int, at: int, col: int, pattern: re.Pattern) -> list[int]:
    """The columns `column_header` names among those a period heads: "3Q26" over "Average Balance | Interest | Rate"."""
    width = len(table.rows[at])
    stop = next((beside for beside in range(col + 1, width) if _at(table.rows[at], beside)), width)
    names = []
    for cells in table.rows[at + 1:row]:
        if _at(cells, 0):
            break
        names.append(cells)
    return [beside for beside in range(col, stop) if any(pattern.search(_at(cells, beside)) for cells in names)]


def quarter_header_columns(table: Table, row: int, end: date, duration: str, source, label: tuple[str, str] | None,
                           dates_of, duration_of) -> list[int] | None:
    """The one column of the period under the nearest such header row above `row`. None where there is none or it leaves
    the column open: the columns are then read as any table's. `label` is the period in the company's own calendar."""
    at = next((index for index in range(row - 1, -1, -1) if _is_quarter_row(table.rows[index])), None)
    if at is None:
        return None
    quarters, years = _periods(table, at)
    if duration == "quarter":
        found = [col for col, text in quarters.items() if label is not None and header_label(text) == label]
    else:
        found = []
        for col, text in years.items():
            caption = _caption(table.rows[:at], col, duration_of)
            day = _MONTH_DAY.search(caption)
            if duration_of(caption) != duration:
                continue
            if any(abs((named - end).days) <= 6 for named in dates_of(f"{day.group(0)}, {text}")) if day else \
                    label == (text, "FY") and duration == "fy":  # "FULL YEAR" over the years
                found.append(col)
    if source.column_header and len(found) == 1:
        found = _named(table, row, at, found[0], re.compile(source.column_header, re.I))
        return found if len(found) == 1 else None
    if len(found) != 1 or source.unit == "percent" and _heads_a_percent_beside(table, row, at, found[0]):
        return None
    return found
