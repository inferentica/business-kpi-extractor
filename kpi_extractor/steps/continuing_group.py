"""A split whose filing moved it to another axis stays the table it was: ASML tagged its new and used systems on the
subsegments axis to 2018 and on the segments axis since, the same three elements in the same note."""
from __future__ import annotations

from dataclasses import replace
from typing import Iterable

from ..xbrl.model import XbrlGroup


def continuing_group(group: XbrlGroup, read: set[str], stored: Iterable[dict]) -> XbrlGroup:
    """`group` under the one stored table whose latest period has exactly its elements, with that table's name, order and
    line keys. Only where the company has no table under the group's own key and the filing reads none under the stored
    one's (`read`: every key of this filing); the elements decide, never the values or the labels."""
    tables: dict[str, list[dict]] = {}
    for row in stored:
        if row["method"] == "xbrl" and row["validation_status"] == "verified" and row["group_kind"] == "revenue_breakdown":
            tables.setdefault(row["group_key"], []).append(row)
    elements = {group.elements.get(key): key for key, _label, _value in group.members}
    if group.key in tables or None in elements or len(elements) != len(group.members):
        return group
    found = []
    for key, rows in tables.items():
        latest = max(row["period_end"] for row in rows)
        lines = {(row.get("locator") or {}).get("member"): row for row in rows if row["period_end"] == latest}
        if key not in read and set(lines) == set(elements):
            found.append((key, lines))
    if len(found) != 1:
        return group
    key, lines = found[0]
    names = {own: lines[element]["kpi_key"] for element, own in elements.items()}

    def rekeyed(values: dict) -> dict:
        return {names.get(own, own): value for own, value in values.items()}

    first = next(iter(lines.values()))
    return replace(group, key=key, label=first["group_label"], order=first["group_order"],
                   members=[(names[own], lines[group.elements[own]]["kpi_label"], value) for own, _label, value in group.members],
                   elements=rekeyed(group.elements), prior=rekeyed(group.prior), year_to_date=rekeyed(group.year_to_date),
                   prior_year_to_date=rekeyed(group.prior_year_to_date))
