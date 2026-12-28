"""Metrics a company prints again after leaving them out for a while.

Molson Coors gave Canada's brand volume growth for Q1 2025, not for the next three quarters, and again for Q1 2026. By then
the line counted as stopped, so the figure was neither read nor queued. A stopped metric's source is tried on each new
filing; the line takes part in the period only where the source gives one figure, so a metric that has really ended adds
nothing to the hand queue."""
from __future__ import annotations

from datetime import timedelta

from .resolve import ONE

# How long after its last figure a metric is still looked for: two years and a quarter, so a yearly one may skip a year.
_LOOKED_FOR = timedelta(days=830)


class Returning:
    """Part of OwnerRefresh (owner/refresh.py)."""

    def _returning(self, period, docs, taken: dict, annual: bool = False) -> dict:
        """The stopped metrics whose source gives one figure for the period. A breakdown's line is left out: one line come
        back would change what its table adds up to."""
        gone = {(entry.group, kpi) for entries in self.replaced.values() for entry in entries for kpi in entry.lines}
        read = self._year if annual else self._quarter
        return {key: line for key, line in self.lines(annual=annual).items()
                if key not in taken and (line.group, line.kpi) not in gone and (annual or line.cadence == "quarter")
                and not line.breakdown and line.last_end >= period.end - _LOOKED_FOR
                and line.last_end < period.end and (annual or not self.year_end_only(line))
                and any(got.found.status == ONE for got in read(line, period, docs))}
