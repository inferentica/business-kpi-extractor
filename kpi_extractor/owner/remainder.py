"""A release total that holds rows no line of its group stores (GroupMapping.release_remainder): Energy Transfer's "All
other", Fox's "Corporate and Other", PACCAR's "Investment income". The lines plus those rows are the printed total, so
the figure the lines tie to is the total less them.

Each row is read from the total's own table, in the total's column or, in a table whose columns are the segments, in the
total's row or in a column the mapping names for the same date (CBRE's "Corporate" column ends a row above the "Core
EBITDA" under "Total Core"), and only to tie the lines: none is ever stored as a figure. A row that is missing, gives more than one
figure, sits elsewhere, or is a cell already counted leaves the total unread: the refresh builds nothing for the table
and never guesses the difference."""
from __future__ import annotations

from datetime import date

from ..documents.document import Document
from ..domain.derivation import less, rounded
from .measure import PER_SHARE, SHARE_COUNT
from .resolve import NONE, ONE, Found, resolve_table
from .sources import TableSource


def cell_key(found: Found) -> tuple | None:
    """The table cell a reading took, or None for anything else."""
    where = found.locator or {}
    return (where["table"], where.get("row"), where.get("col")) if "table" in where else None


def _named_column(source: TableSource, got: Found, total: Found) -> bool:
    """Whether the mapping names the row's column by its header and that column is dated as the total's is."""
    day = got.locator.get("column_date")
    return source.column_header is not None and day is not None and day == total.locator.get("column_date")


def less_remainder(document: Document | None, total_source: TableSource, total: Found, rows: list[TableSource],
                   end: date, duration: str, taken: frozenset = frozenset(), label: tuple[str, str] | None = None) -> Found:
    """The figure a group's lines tie to: the total (already read, one figure) less its remainder rows, with the printed
    total and each row in the locator. `taken` holds the cells the group's lines read, which no remainder row may count
    again; `label` is the period in the company's calendar, as the total was read with. Where any row cannot be read: no
    figure, and why."""
    problems, read, used = [], [], set(taken)
    own = cell_key(total)
    for source in rows:
        name = f"remainder row {source.row!r}"
        if source.unit != "amount" or source.scale != total_source.scale:
            problems.append(f"{name} is not read as the total is (an amount at {total_source.scale:g})")
            continue
        got = resolve_table(document, source, end, duration, table_id=own[0], label=label)
        if got.status != ONE:
            problems.append(f"{name} in the total's table: {got.reason}")
            continue
        cell, label = cell_key(got), got.locator.get("row_label") or ""
        if cell == own:
            problems.append(f"{name} reads the total's own cell")
        elif cell[1] != own[1] and cell[2] != own[2] and not _named_column(source, got, total):
            problems.append(f"{name} is neither in the total's column or row nor in a named column of its date")
        elif cell in used:
            problems.append(f"{name} reads a cell already counted by a line or another remainder row")
        elif PER_SHARE.search(label) or SHARE_COUNT.search(label):
            problems.append(f"{name} reads {label!r}, a per-share figure or share count")
        else:
            used.add(cell)
            read.append({"row_label": label, "value": got.value, "table": cell[0], "row": cell[1], "col": cell[2]})
    if problems:
        return Found(NONE, reason="; ".join(problems), locator=total.locator, basis=True)
    return Found(ONE, rounded(less(total.value, [entry["value"] for entry in read]), 2),  # TOTAL - ROWs
                 locator={**total.locator, "total_printed": total.value, "total_remainder": read})


def remainder_problems(sources, releases=()) -> list[tuple[str, str, str]]:
    """Each group whose release remainder cannot serve its total, as (group, "remainder", why): no release table total
    to add it to, a row that is the total's or a line's own source, a row not read as the total is, or (given `releases`,
    (document, period end) pairs) a release in which the total or a row does not resolve."""
    problems = []
    for group, mapping in sorted(sources.groups.items()):
        if not mapping.release_remainder:
            continue

        def bad(why: str, group=group) -> None:
            problems.append((group, "remainder", f"{group}: {why}"))

        total = mapping.release_total
        if not isinstance(total, TableSource):
            bad("a release remainder is mapped with no release table total to add it to")
            continue
        lines = [m.release for key, m in sources.lines.items() if key.split(".")[0] == group and m.release is not None]
        seen: list[TableSource] = []
        for source in mapping.release_remainder:
            if source == total or source in lines or source in seen:
                bad(f"remainder row {source.row!r} is the source of the total, of a line or of another remainder row")
            if source.unit != "amount" or source.scale != total.scale:
                bad(f"remainder row {source.row!r} is not read as the total is (an amount at {total.scale:g})")
            seen.append(source)
        for document, end in releases:
            found = resolve_table(document, total, end, "quarter")
            if found.status == ONE:
                found = less_remainder(document, total, found, mapping.release_remainder, end, "quarter")
            if found.status != ONE:
                bad(f"the release for {end.isoformat()} does not resolve: {found.reason}")
    return problems
