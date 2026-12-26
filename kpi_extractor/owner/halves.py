"""Half-year lines in the owner-locked refresh: a table whose stored sub-annual rows are H1/H2 (BHP: fiscal year to
30 June, half-year results on a 6-K without XBRL, the year on a 20-F with XBRL). Such a line is never read for a quarter:
- its half-year report queues H1 by hand (the 6-K has no XBRL; it is never stored as Q2);
- its annual report adds FY from the line's source, and H2 = FY less the year's stored H1 as a derived row (`derived_as`
  "FY - H1"); a table whose H1 is not stored gets no H2: it is queued by hand.
"""
from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from ..domain.derivation import less, rounded
from ..domain.fiscal import fiscal_year_next
from ..sources.base import FilingRef
from .periods import (_HALVES, _NEXT_HALF, _NEXT_YEAR, _SAME_PERIOD, FilingOutcome, HandRead, OwnerPlan, Period, Reading,
                      _Docs, _day, report_source)
from .resolve import NONE, ONE, Found
from .sources import LineMapping

if TYPE_CHECKING:
    from .refresh import OwnerLine


def _merged(outcomes: list[FilingOutcome]) -> list[FilingOutcome]:
    """One record per filing where the quarterly and the half-year lines both read it: its notes together, held if
    either holds it."""
    out: dict[str, FilingOutcome] = {}
    for outcome in outcomes:
        first = out.get(outcome.ref.accession)
        if first is None:
            out[outcome.ref.accession] = outcome
            continue
        first.notes = [*first.notes, *(note for note in outcome.notes if note not in first.notes)]
        if outcome.status == "needs_review":
            first.status = "needs_review"
        if first.fiscal_period is None:
            first.fiscal_year, first.fiscal_period, first.period_end = outcome.fiscal_year, outcome.fiscal_period, outcome.period_end
    return list(out.values())


class HalfYears:
    """The half-year part of OwnerRefresh (a mixin: it reads the refresh's lines, sources and readers)."""

    # --- half-year lines --------------------------------------------------------------------------------------------

    def _latest_half(self, lines: dict[str, OwnerLine]) -> Period | None:
        """The newest stored half of the half-year lines; a stored FY is its year's H2 (they end on the same day)."""
        halves = [v for v in self.values if v["fiscal_period"] in (*_HALVES, "FY")
                  and f"{v['group_key']}.{v['kpi_key']}" in lines]
        if not halves:
            return None
        newest = max(halves, key=lambda v: (_day(v["period_end"]), v["fiscal_year"], v["fiscal_period"] != "FY"))
        return Period(str(newest["fiscal_year"]), "H2" if newest["fiscal_period"] == "FY" else newest["fiscal_period"],
                      _day(newest["period_end"]))

    def _plan_halves(self, plan: OwnerPlan, reports: list[FilingRef], releases: list[FilingRef],
                     lines: dict[str, OwnerLine], with_annual: bool) -> None:
        """The half-year lines' new periods: a half-year report's H1 (read by hand), an annual report's FY and H2."""
        latest = self._latest_half(lines)
        current = self.current_lines("half")
        for cluster in self._clusters(reports, releases):
            docs = _Docs(release=next((r for r in reversed(cluster) if r.role == "earnings_release"), None),
                         report=next((r for r in reversed(cluster) if r.role == "periodic_report"), None))
            end, days = docs.newest().period_end, (docs.newest().period_end - latest.end).days
            if end < latest.end - _SAME_PERIOD:
                for ref in cluster:
                    plan.filings.append(FilingOutcome(ref, "processed", [
                        "owner-built period: the owner-locked refresh leaves it as the owner built it"], period_end=ref.period_end))
                continue
            if abs(end - latest.end) <= _SAME_PERIOD:
                period = Period(latest.fiscal_year, latest.fiscal_period, latest.end)
            elif _NEXT_HALF[0] <= days <= _NEXT_HALF[1]:
                try:
                    period = latest.following(end)
                except ValueError:
                    period = None
            elif docs.annual and latest.fiscal_period == "H2" and _NEXT_YEAR[0] <= days <= _NEXT_YEAR[1]:
                # The year after the newest stored one with its H1 never stored: FY is read, H2 waits for the owner.
                next_fy = fiscal_year_next(latest.fiscal_year)
                period = Period(next_fy, "H2", end) if next_fy is not None else None
            else:
                period = None
            if period is None or (docs.annual and period.fiscal_period != "H2"):
                reason = (f"the filing's period ends {end.isoformat()}, not the half after {latest.label} "
                          f"({latest.end.isoformat()}): a half is missing or the fiscal calendar changed")
                plan.hand.append(HandRead("", "", "", "", end.isoformat(), "gap", reason, docs.newest().accession,
                                          docs.newest().source_url))
                for ref in cluster:
                    plan.filings.append(FilingOutcome(ref, "needs_review", [f"owner-locked refresh: {reason}"], period_end=end))
                continue
            self._half_period(plan, period, docs, current, with_annual)
            if period.end > latest.end:
                latest = period

    def _half_period(self, plan: OwnerPlan, period: Period, docs: _Docs, lines: dict[str, OwnerLine],
                     with_annual: bool) -> None:
        start = (len(plan.rows), len(plan.hand))
        existing = self._rows_in(period.fiscal_year, period.fiscal_period, lines)
        readonly = any(row.get("owner_decision") for row in existing.values())
        notes: list[str] = []

        def hand(line: OwnerLine, reason: str, kind: str = "hand") -> None:
            if not readonly and line.key not in existing:
                ref = docs.newest()
                plan.hand.append(HandRead(line.group, line.kpi, period.fiscal_year, period.fiscal_period,
                                          period.end.isoformat(), kind, reason, ref.accession, ref.source_url))

        if period.fiscal_period == "H1":
            # A half-year report is a 6-K without XBRL (BHP's interim results): its H1 is read by hand, never a quarter.
            for line in lines.values():
                hand(line, f"the half-year report has no XBRL: read {line.template.get('kpi_label') or line.kpi} for "
                           f"{period.label} by hand")
        elif not docs.annual:
            notes.append(f"the half-year lines wait for the FY {period.fiscal_year} annual report")
        else:
            year = Period(period.fiscal_year, "FY", docs.report.period_end)
            fy_existing = self._rows_in(year.fiscal_year, "FY", lines)
            annual = {key: line for key, line in self.lines(annual=True).items()
                      if with_annual and line.last_end >= year.end - timedelta(days=400)}
            fy_lines = {key: line for key, line in {**lines, **annual}.items() if self.sources.group(line.group).fy_rows
                        and not (self.sources.line(line.group, line.kpi) or LineMapping()).balance
                        and ((self.sources.line(line.group, line.kpi) or LineMapping()).report is not None or key in annual)}
            self._settle(plan, year, {key: self._year(line, year, docs) for key, line in fy_lines.items()}, fy_lines,
                         fy_existing, any(row.get("owner_decision") for row in fy_existing.values()), docs, "fy",
                         quiet=set(lines))
            h1 = self._rows_in(period.fiscal_year, "H1", lines)
            coded: dict[str, OwnerLine] = {}
            for group in sorted({line.group for line in lines.values()}):
                members = {key: line for key, line in lines.items() if line.group == group}
                no_h1 = sorted(key for key, line in members.items() if key not in h1
                               and not self._balance(line))
                for key, line in members.items():
                    mapping = self.sources.line(line.group, line.kpi)
                    label = line.template.get("kpi_label") or line.kpi
                    if mapping is None or report_source(mapping, docs.report) is None:
                        why = mapping.hand if mapping and mapping.hand else "no report source is mapped for this line"
                        hand(line, f"{why}: read {label} for {period.label} by hand",
                             "hand" if mapping and mapping.hand else "unmapped")
                    elif no_h1:
                        # H2 = FY less H1 needs the year's H1; a table missing one is not derived in part.
                        hand(line, f"H1 {period.fiscal_year} is not stored for {', '.join(no_h1)}, so H2 = FY less H1 "
                                   f"is not derived: read {label} for H1 and H2 {period.fiscal_year} by hand")
                    else:
                        coded[key] = line
            readings = {key: [self._second(line, period, docs, h1.get(key))] for key, line in coded.items()}
            self._settle(plan, period, readings, coded, existing, readonly, docs, "half")
            self._year_end_rows(plan, period, year, lines, existing, start)
        rows, queued = len(plan.rows) - start[0], len(plan.hand) - start[1]
        held = sum(1 for row in plan.rows[start[0]:] if row["validation_status"] == "needs_review")
        notes.insert(0, f"owner-locked refresh, {period.label}: {rows} figures written ({held} held), {queued} to read by hand")
        if readonly:
            notes.append("the period is owner-decided: its figures were kept, only lines with no figure were filled")
        for ref in (ref for ref in (docs.release, docs.report) if ref is not None):
            plan.filings.append(FilingOutcome(ref, "needs_review" if queued or held else "processed", notes,
                                              period.fiscal_year, period.fiscal_period, period.end))
        plan.log.append(f"{self.symbol}: {notes[0]}")

    def _balance(self, line: OwnerLine) -> bool:
        mapping = self.sources.line(line.group, line.kpi) or LineMapping()
        return mapping.balance or bool(getattr(mapping.report, "instant", False))

    def _second(self, line: OwnerLine, period: Period, docs: _Docs, h1: dict | None) -> Reading:
        """H2: a balance read at the year's end, else the annual report's year less the stored H1."""
        source = report_source(self.sources.line(line.group, line.kpi), docs.report)
        if self._balance(line):
            return self._read(source, docs.report, period.end, "fy", "report")
        return self._second_half(source, period, docs, float(h1["value"]), h1)

    def _second_half(self, source, period: Period, docs: _Docs, first: float | None, h1: dict | None = None,
                     why_not: str = "") -> Reading:
        """H2 = the annual report's year less the year's H1 as stored (`first`)."""
        year = self._read(source, docs.report, docs.report.period_end, "fy", "report")
        where = f"{year.where} less H1 {period.fiscal_year} as stored"
        if first is None:
            return Reading(Found(NONE, reason=f"H2 not derived: {why_not}"), "derived", docs.report, where)
        if year.found.status != ONE:
            return Reading(Found(year.found.status, reason=f"H2 not derived: {year.found.reason}", basis=year.found.basis,
                                 candidates=[rounded(less(c, [first]), 2) for c in year.found.candidates]),
                           "derived", docs.report, where, year.scale)
        value = rounded(less(year.found.value, [first]), 2)  # FY - H1 (domain/derivation.py)
        fy = period.fiscal_year
        return Reading(Found(ONE, value, locator={
            "fy": year.found.value, "h1": first, "fy_source": year.found.locator,
            "h1_source": {"accession": h1.get("source_accession"), "method": h1.get("method")} if h1 else None,
            "derived_as": "FY - H1",
            "derived_from": [{"period": f"{fy}-FY", "value": year.found.value}, {"period": f"{fy}-H1", "value": first}]}),
            "derived", docs.report, where, year.scale)

    def _first_half_total(self, group: str, fiscal_year: str) -> float | None:
        """The H1 total a group's H2 total is the year's less: as stored with its H1 rows, else their sum."""
        rows = [v for v in self.values if v["group_key"] == group and v["fiscal_year"] == fiscal_year
                and v["fiscal_period"] == "H1"]
        if not rows:
            return None
        totals = [v["locator"]["total"] for v in rows if isinstance(v.get("locator"), dict) and v["locator"].get("total") is not None]
        return float(totals[0]) if totals else sum(float(v["value"]) for v in rows)
