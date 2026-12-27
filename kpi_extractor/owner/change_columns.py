"""The undated percent column of a one-period table: "Organic Change" beside "2026 | 2025"."""
from __future__ import annotations

import re
from datetime import date


_QUARTER = re.compile(r"\bquarter\b|\bthree months\b", re.I)
_TO_DATE = re.compile(r"\b(?:six|nine|twelve) months\b|\byear[- ]to[- ]date\b|\b(?:full|fiscal) year\b|\byears? ended\b", re.I)


def _names_both(header: str) -> bool:
    """A title over the whole table that names both its blocks ("Net Sales for Second Quarter and First Six Months")
    says nothing of one column's duration: the block's dated columns do."""
    return bool(_QUARTER.search(header) and _TO_DATE.search(header))


def undated_change_columns(columns: dict[int, tuple[list[date], str | None, str]], picked: list[int],
                           pattern: re.Pattern) -> list[int]:
    """The columns a percent source's `column_header` names that carry no date of their own: Willis Towers Watson's
    "Three Months Ended September 30, | 2026 | 2025 | % Change | ... | Organic Change". Such a column is the change of the
    period the table's dated columns print, so it is read only where the period's own column (`picked`) is the table's
    latest and every dated column names that one duration. The year-ago column beside it has no change printed: asked for
    that quarter, the column would give this year's change as last year's and read as a restatement. A table that also
    prints the year to date leaves it open which period's change the column holds, and a column naming another duration
    is another period's: neither is read."""
    durations = {info[1] for info in columns.values() if info[0]}
    if not picked or len(durations) != 1:
        return []
    latest = max(day for info in columns.values() for day in info[0])
    if not any(latest in columns[col][0] for col in picked):
        return []
    return [col for col, (dates, duration, header) in columns.items()
            if not dates and (duration in (None, *durations) or _names_both(header)) and pattern.search(header)]
