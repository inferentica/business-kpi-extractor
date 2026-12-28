"""A fiscal year's rows in the owner-locked refresh: what a 10-K (with the year's release) gives each line for its FY."""
from __future__ import annotations

from ..domain.derivation import NON_ADDITIVE_UNITS
from ..rules.scale import _PER_UNIT_KPI
from .periods import _QUARTERS, Period, Reading, _day, _Docs
from .resolve import NONE, Found
from .sources import LineMapping, TableSource
from .text_source import enabled_rule, enabled_text


# What a row this refresh writes holds (owner/refresh.py `_row`): a stored row's own bookkeeping is never copied.
_ROW = ("symbol", "group_key", "kpi_key", "fiscal_year", "fiscal_period", "period_end", "group_label", "group_kind", "group_order",
        "kpi_label", "kpi_order", "unit", "currency", "value", "method", "validation_status", "reconciliation_error_pct", "notes",
        "source_accession", "source_url", "filed_at", "locator")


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

    def year_end_only(self, line: OwnerLine) -> bool:
        """Whether the line is given at year end alone: its newest two stored quarters are Q4 (VEEV's and OKTA's customer counts)."""
        quarters = sorted((str(row["period_end"]), row["fiscal_period"]) for row in self.values if row["group_key"] == line.group
                          and row["kpi_key"] == line.kpi and row["fiscal_period"] in _QUARTERS and row.get("value") is not None)
        return {period for _, period in quarters[-2:]} == {"Q4"}

    def _year_lines(self, lines: dict, annual: dict) -> dict:
        """The lines a 10-K's year is asked of: those its report or the Q4 release gives it for, and those whose year the
        owner keeps although only their quarter's sentence is mapped, or none is: read by hand, the year is queued beside
        its fourth quarter (Packaging Corp's 2025: 10 years left unsaid), never unsaid."""
        out = {}
        for key, line in {**lines, **annual}.items():
            mapping = self.sources.line(line.group, line.kpi) or LineMapping()
            if self.sources.group(line.group).fy_rows and not mapping.balance and (
                    mapping.report is not None or key in annual or self._year_in_release(line)
                    or ((mapping.text or mapping.text_year or mapping.remainder or mapping.hand) and self._keeps_year(line))):
                out[key] = line
        return out

    def _keeps_year(self, line) -> bool:
        """Whether the owner stores the line's years still: an FY row within two years of its newest quarter."""
        return any(row["group_key"] == line.group and row["kpi_key"] == line.kpi and row["fiscal_period"] == "FY"
                   and row.get("value") is not None and (line.last_end - _day(row["period_end"])).days <= 740 for row in self.values)

    def _year(self, line, year: Period, docs: _Docs) -> list[Reading]:
        mapping = self.sources.line(line.group, line.kpi)
        if mapping is not None and (text := enabled_rule(mapping.text_year)) is not None:
            ref = docs.release_of_year if text.document == "release" else docs.report
            return [self._read(text, ref, year.end, "fy", "release" if text.document == "release" else "report", year) if ref is not None
                    else Reading(Found(NONE, reason="the year's Q4 release is not listed"), "release", docs.report, "")]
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
        if mapping is not None and mapping.report is None and mapping.text is not None and line.cadence != "fy":
            return [Reading(Found(NONE, reason="its sentence is mapped for the quarter, none for the year"), "report", docs.report, "")]
        if mapping is None or mapping.report is None:
            return []
        return [self._read(mapping.report, docs.report, year.end, "fy", "report")]

    def _year_end(self, source, period: Period, docs: _Docs) -> Reading:
        """A year-end figure in the annual report: its fourth-quarter column, else the column headed by the year alone
        ("2025 | 2024 | 2023" over Edison International's customers by class), which at the year's end is the same day."""
        reading = self._read(source, docs.report, period.end, "quarter", "report")
        if reading.found.status != NONE or not isinstance(source, TableSource) or source.span is not None:
            return reading
        by_year = self._read(source, docs.report, docs.report.period_end, "fy", "report")
        return by_year if by_year.found.status != NONE else reading

    def _keeps_year_end(self, line, fiscal_year: str) -> bool:
        """Whether the owner stores the line's year as its year-end figure: FY equals the last quarter (or half) in every
        year with both, the newest of them one of the two before `fiscal_year` (older ones alone say that FY rows have
        stopped). One year is no proof: Wynn's tables at Encore Boston Harbor, an average, were equal in 2025 alone."""
        years: dict[str, dict[str, float]] = {}
        for row in self.values:
            if row["group_key"] == line.group and row["kpi_key"] == line.kpi and row.get("value") is not None \
                    and row["fiscal_period"] in ("FY", "Q4", "H2") and str(row["fiscal_year"]) < fiscal_year:
                years.setdefault(str(row["fiscal_year"]), {})["FY" if row["fiscal_period"] == "FY" else "end"] = float(row["value"])
        both = [year for year, got in years.items() if len(got) == 2]
        if not both or not (newest := max(both)).isdigit() or not fiscal_year.isdigit():
            return False
        return int(newest) >= int(fiscal_year) - 2 and all(years[year]["FY"] == years[year]["end"] for year in both)

    def _year_end_rows(self, plan, period: Period, year: Period, lines: dict, existing: dict, start: tuple[int, int]) -> None:
        """The FY rows of balance lines: the year-end figure is the year's, so each is its fourth quarter's row again (as
        written in this run, else as stored), held where that is held. None for a line whose fourth quarter waits for a
        person, or whose stored rows do not say the year is the year-end figure."""
        written = {f"{row['group_key']}.{row['kpi_key']}": row for row in plan.rows[start[0]:]
                   if row["fiscal_period"] == period.fiscal_period}
        by_hand = {f"{entry.group_key}.{entry.kpi_key}" for entry in plan.hand[start[1]:]}
        have = self._rows_in(year.fiscal_year, "FY", lines)
        for key, line in lines.items():
            row = written.get(key) or existing.get(key)
            if row is None or row.get("value") is None or key in have or key in by_hand \
                    or not (self.sources.line(line.group, line.kpi) or LineMapping()).balance \
                    or not self.sources.group(line.group).fy_rows or not self._keeps_year_end(line, year.fiscal_year) \
                    or (line.group, line.kpi, year.fiscal_year, "FY") in self.rejected:
                continue
            note = f"FY {year.fiscal_year} is the year-end figure, the same as {period.label}'s"
            copy = {**{name: row.get(name) for name in _ROW}, "fiscal_period": "FY", "period_end": year.end.isoformat(),
                    "notes": [*(row.get("notes") or []), note]}
            plan.rows.append(copy)
            if id(row) in plan.evidence:
                plan.evidence[id(copy)] = (copy, *plan.evidence[id(row)][1:])

    def _adds_up(self, line) -> bool:
        """Whether the line's quarters make its year, so that Q4 = year less nine months is a quarter. The owner's own
        stored years say it (ADR, RevPAR, active customers: four quarters are four times the year). A line whose fourth
        quarter no filing prints has no whole year: its first three quarters say it, each of them about as large as the year
        (NRG's average and ending customers). A line with neither is judged by its unit and its label (percent, ratio,
        per-unit price)."""
        if line.template.get("unit") in NON_ADDITIVE_UNITS:
            return False
        years: dict[str, dict[str, float]] = {}
        for row in self.values:
            if row["group_key"] == line.group and row["kpi_key"] == line.kpi and row.get("value") is not None:
                years.setdefault(str(row["fiscal_year"]), {})[row["fiscal_period"]] = float(row["value"])
        whole = [y for y in years.values() if "FY" in y and all(q in y for q in ("Q1", "Q2", "Q3", "Q4"))]
        if not whole:
            three = [y for y in years.values() if y.get("FY") and all(q in y for q in ("Q1", "Q2", "Q3"))]
            if three and all(0.5 <= y[q] / y["FY"] <= 2 for y in three for q in ("Q1", "Q2", "Q3")):
                return False
            return not _PER_UNIT_KPI.search(str(line.template.get("kpi_label") or ""))
        # Restated quarters and rounding move a sum by a few percent; four quarters of a rate or a count are 300% off.
        return any(abs(sum(y[q] for q in ("Q1", "Q2", "Q3", "Q4")) - y["FY"]) <= 0.1 * max(
            abs(y["FY"]), sum(abs(y[q]) for q in ("Q1", "Q2", "Q3", "Q4"))) for y in whole)
