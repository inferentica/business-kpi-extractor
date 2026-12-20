"""Restated comparatives in the owner-locked refresh: a new filing whose year-ago column gives a line's stored figure
differently.

A filing that prints the year-ago period differently from the figure the line stores has restated or recast it: a
correction, or a reorganization that moved business between lines (Campbell's fiscal 2027 10-Q, which moved Pepperidge
Farm frozen from Snacks to Meals & Beverages and printed Q1 FY2026 Meals & Beverages at 1,699 where the line stores
1,665). Whether the line continues across it is an identity decision: the issuer's disclosures must establish unchanged
scope, definition and basis, and the size of the difference never decides it. So the refresh does not continue the line
by itself: the table's new period is a basis change, built by nobody until the owner decides (the hand-reading queue,
kind "basis"). The stored figures stay as they are; nothing is overwritten.

Only a line read from a table or an XBRL fact is compared, from the very source its new figure was read from, at the
stored row's own period end. A year-ago column the source does not give (no fact, no column) proves nothing and is not
a restatement. Figures within rounding of each other (half the printed scale) are the same figure. A line the owner marked `rebased`
(an organic measure, whose year-ago figure the issuer computes anew each period) is not compared.
"""
from __future__ import annotations

from .periods import Period, _day
from .resolve import ONE
from .sources import TableSource, XbrlSource


def restated(reading_value: float, stored: float, scale: float) -> bool:
    """Whether a year-ago figure and the stored one differ by more than rounding at the printed scale."""
    magnitude = max(abs(reading_value), abs(stored))
    scale_value = scale or 1.0
    if magnitude < 1.0 or (min(abs(reading_value), abs(stored)) == 0 and magnitude <= 1.0):
        rounding = 0.51 * scale_value if scale_value > 1.0 else 0.0
        return abs(reading_value - stored) > max(1e-4 * magnitude, rounding)
    return abs(reading_value - stored) > max(1.0, 1e-4 * magnitude, 0.51 * scale_value)


class RestatedComparatives:
    """Mixin for OwnerRefresh: the year-ago column of the filing a group's new figures were read from, against the
    figures the group's lines store for that period."""

    def _restated(self, period: Period, members: dict, chosen: dict, duration: str) -> list[str]:
        """Why each line of the group is restated in this filing's year-ago column; empty when none is."""
        if not period.fiscal_year.isdigit():
            return []
        ago_year = str(int(period.fiscal_year) - 1)
        reasons = []
        for key, line in members.items():
            reading = chosen.get(key)
            if (reading is None or reading.ref is None or reading.origin not in ("report", "release")
                    or not isinstance(reading.source, (XbrlSource, TableSource))):
                continue
            if isinstance(reading.source, TableSource) and reading.source.column is not None:
                continue  # a fixed column holds this period's figure only: it has no year-ago figure to compare (NKE's growth)
            mapping = self.sources.line(line.group, line.kpi)
            if mapping is not None and mapping.rebased:
                continue  # its year-ago figure is re-based every period by the measure's definition, never a restatement
            stored = next((row for row in self.values if row["group_key"] == line.group and row["kpi_key"] == line.kpi
                           and str(row["fiscal_year"]) == ago_year and row["fiscal_period"] == period.fiscal_period
                           and row.get("value") is not None and row.get("period_end")), None)
            if stored is None:
                continue
            ago = self._read(reading.source, reading.ref, _day(stored["period_end"]), duration, reading.origin)
            if ago.found.status != ONE or not restated(ago.found.value, float(stored["value"]), ago.scale):
                continue
            label = f"{period.fiscal_period} {ago_year}" if period.fiscal_period != "FY" else f"FY {ago_year}"
            reasons.append(f"{key}: {reading.ref.form} {reading.ref.accession} restates {label} as "
                           f"{ago.found.value:,.0f}, the line stores {float(stored['value']):,.0f} (a restated or recast "
                           "comparative: whether the line continues is the owner's decision)")
        return reasons
