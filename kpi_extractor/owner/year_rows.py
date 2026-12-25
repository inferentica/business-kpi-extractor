"""A fiscal year's rows in the owner-locked refresh: what a 10-K (with the year's release) gives each line for its FY."""
from __future__ import annotations

from ..domain.derivation import NON_ADDITIVE_UNITS
from ..rules.scale import _PER_UNIT_KPI
from .periods import Period, Reading, _Docs
from .resolve import NONE, Found
from .text_source import enabled_text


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
        if mapping is not None and mapping.report is None and line.cadence == "fy" \
                and (text := enabled_text(mapping)) is not None and text.document == "report":
            # A line the owner keeps by year alone (Teledyne's share of sales outside the United States): the annual
            # report's sentence gives the year. A quarterly line's sentence there is not taken for its year.
            return [self._read(text, docs.report, year.end, "fy", "report", year)]
        if mapping is None or mapping.report is None:
            return []
        return [self._read(mapping.report, docs.report, year.end, "fy", "report")]

    def _adds_up(self, line) -> bool:
        """Whether the line's quarters make its year, so that Q4 = year less nine months is a quarter. The owner's own
        stored years say it (ADR, RevPAR, active customers: four quarters are four times the year); a line with no whole
        stored year is judged by its unit and its label (percent, ratio, per-unit price)."""
        if line.template.get("unit") in NON_ADDITIVE_UNITS:
            return False
        years: dict[str, dict[str, float]] = {}
        for row in self.values:
            if row["group_key"] == line.group and row["kpi_key"] == line.kpi and row.get("value") is not None:
                years.setdefault(str(row["fiscal_year"]), {})[row["fiscal_period"]] = float(row["value"])
        whole = [y for y in years.values() if "FY" in y and all(q in y for q in ("Q1", "Q2", "Q3", "Q4"))]
        if not whole:
            return not _PER_UNIT_KPI.search(str(line.template.get("kpi_label") or ""))
        # Restated quarters and rounding move a sum by a few percent; four quarters of a rate or a count are 300% off.
        return any(abs(sum(y[q] for q in ("Q1", "Q2", "Q3", "Q4")) - y["FY"]) <= 0.1 * max(
            abs(y["FY"]), sum(abs(y[q]) for q in ("Q1", "Q2", "Q3", "Q4"))) for y in whole)
