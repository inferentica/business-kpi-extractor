"""A fiscal year's rows in the owner-locked refresh: what a 10-K (with the year's release) gives each line for its FY."""
from __future__ import annotations

from .periods import Period, Reading, _Docs
from .resolve import NONE, Found


class YearRows:
    """The FY-reading part of OwnerRefresh (a mixin: it reads the refresh's sources and readers)."""

    def _year_in_release(self, line) -> bool:
        """Whether the line is read from releases alone and the owner keeps its FY rows (MLM's shipments, price per ton and
        gross profit per ton): its year is the Q4 release's full-year column, or a hand entry when that does not print it."""
        mapping = self.sources.line(line.group, line.kpi)
        return mapping is not None and mapping.release is not None and mapping.report is None and mapping.interim is None \
            and not mapping.balance and any(
                row["group_key"] == line.group and row["kpi_key"] == line.kpi and row["fiscal_period"] == "FY"
                and row.get("value") is not None for row in self.values)

    def _year(self, line, year: Period, docs: _Docs) -> list[Reading]:
        mapping = self.sources.line(line.group, line.kpi)
        if mapping is not None and mapping.report is None and self._year_in_release(line):
            release = docs.release_of_year
            if release is None:
                return [Reading(Found(NONE, reason="the year's Q4 release is not listed"), "release", docs.report, "")]
            if mapping.release.column is not None or mapping.release.span is not None:
                # A source that names its column by index (or a span every quarter's release prints) cannot find the year's.
                return [Reading(Found(NONE, reason="the line's release source names a fixed column, so the year's column is not read"),
                                "release", release, "")]
            return [self._read(mapping.release, release, year.end, "fy", "release")]
        if mapping is None or mapping.report is None:
            return []
        return [self._read(mapping.report, docs.report, year.end, "fy", "report")]
