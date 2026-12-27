"""Which owner lines are quarterly: the cadence a line keeps now, from its owner-decided rows.

A line that stored quarters once and only years since is an annual line (RBC's Revenue by Geography: quarters to FY2017,
years after). Read as quarterly, its new year was never read and its table was held as a basis change (Q4 FY2026)."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Iterable

from .periods import _day

# A line's quarters count as current when they end within about a year of its newest FY row.
_QUARTERS_BESIDE_YEAR = timedelta(days=400)
# A table whose lines all have a whole year and no quarter in it is annual at once (Otis's Revenue by Geography: quarters to
# Q4 2024, then the 10-K's years alone). One line of a table still given by quarter keeps the longer limit: it has stopped.
_TABLE_QUARTERS_BESIDE_YEAR = timedelta(days=300)


def quarterly_line_keys(values: Iterable[dict]) -> set[str]:
    """The `group.kpi` keys whose newest owner-decided quarter (or half) is not years older than their newest FY row."""
    newest: dict[bool, dict[str, date]] = {True: {}, False: {}}  # per line: its newest FY row, its newest other row
    for value in values:
        if value.get("owner_decision"):
            key, end = f"{value['group_key']}.{value['kpi_key']}", _day(value["period_end"])
            kind = newest[value["fiscal_period"] == "FY"]
            if key not in kind or end > kind[key]:
                kind[key] = end
    tables: dict[bool, dict[str, date]] = {True: {}, False: {}}  # the same per table
    for kind, ends in newest.items():
        for key, end in ends.items():
            group = key.split(".")[0]
            tables[kind][group] = max(end, tables[kind].get(group, end))
    annual = {group for group, end in tables[False].items()
              if group in tables[True] and end < tables[True][group] - _TABLE_QUARTERS_BESIDE_YEAR}
    return {key for key, end in newest[False].items()
            if key not in newest[True] or (end >= newest[True][key] - _QUARTERS_BESIDE_YEAR and key.split(".")[0] not in annual)}


def metric_year_ends(values: Iterable[dict], sources) -> dict[str, date]:
    """The newest owner-decided FY row's end of every metric a source reads. A quarterly metric with a recent year is still
    reported: CNA Specialty's rate change stood blank in Q2 and Q3 2024 and was printed for the year, and its first
    quarter of 2025 was neither read nor queued. A breakdown's line is left to its quarters: one that has stopped would
    hold the whole table."""
    ends: dict[str, date] = {}
    for value in values:
        if value.get("owner_decision") and value["fiscal_period"] == "FY" and value.get("group_kind") != "revenue_breakdown" \
                and value.get("value") is not None and (mapping := sources.line(value["group_key"], value["kpi_key"])) \
                and (mapping.release or mapping.report or mapping.interim):
            key, end = f"{value['group_key']}.{value['kpi_key']}", _day(value["period_end"])
            ends[key] = max(end, ends.get(key, end))
    return ends
