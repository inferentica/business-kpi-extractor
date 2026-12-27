"""Splits completed by a member tagged to a coarser place than their own lines."""
from __future__ import annotations

from itertools import combinations


def rounding_unit(value: float) -> float:
    """The place a tagged figure is rounded to, read from its trailing zeros (200,000,000 → 100,000,000)."""
    unit, whole = 1.0, abs(round(value))
    while whole and whole % 10 == 0 and unit < 1e12:
        whole //= 10
        unit *= 10
    return unit


def refined_rest(members: dict[str, float], siblings: dict[str, float], total: float | None) -> dict[str, float] | None:
    """One member completing a split, tagged to a coarser place than the split's own (Netflix's DVD in its 10-Ks, "$0.2
    billion" beside regions to the thousand): what revenue leaves after the split, when that rounds to the tagged
    figure, is the same figure to more places (FY2020: 239.4 million against 200 million). None otherwise."""
    if not total or len(siblings) != 1:
        return None
    member, tagged = next(iter(siblings.items()))
    unit = rounding_unit(tagged)
    rest = total - sum(members.values())
    if unit < 1e6 or rest <= 0 or max(rounding_unit(value) for value in members.values()) >= unit:
        return None
    return {member: rest} if abs(rest - tagged) <= unit / 2 else None


def completing_rows(members: dict[str, float], alone: dict[str, float], fixed: str, total: float | None) -> dict[str, float]:
    """The rows tagged alone on a fixed member's axis that complete a split of that member: ASML's new and used systems
    are its Product revenue, and its service sales the rest. Where the split adds up to the fixed member's own figure,
    only the one set of rows that makes up what is left of revenue, so another split on that axis (ASML's technologies,
    tagged beside Product) is not joined to it; every other row where that cannot be told."""
    siblings = {member: value for member, value in alone.items() if member != fixed}
    figure = alone.get(fixed)
    if not total or not figure or abs(sum(members.values()) - figure) > abs(figure) * 1e-5:
        return siblings
    for size in (1, 2, 3):
        found = [rows for rows in combinations(siblings.items(), size)
                 if abs(figure + sum(value for _member, value in rows) - total) <= abs(total) * 1e-5]
        if found:
            return dict(found[0]) if len(found) == 1 else siblings
    return siblings
