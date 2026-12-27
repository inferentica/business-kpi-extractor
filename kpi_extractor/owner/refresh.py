"""The owner-locked refresh: what a new filing adds to an owner-built company (business_kpi_specs.model = 'owner').

The owner's decision (2026-11-25): keep the refresh running, but a new filing only fills its new period into the lines
that already exist; every existing period stays as the owner left it. So, for each new filing:
- Its period is the quarter after the newest stored one (or that newest quarter itself, for a 10-Q following its release).
  Anything else (a skipped quarter) goes to the owner's hand pass.
- In a period holding any owner-decided row, every stored figure stays as it is: a later filing that gives one
  differently becomes a hand-reading entry. A line with no figure in it yet is filled by code like any new period, but
  only when its figure is verified (one figure, its table tied); a held one goes to the hand pass instead (owner,
  2026-12-01: a release read by hand must not keep its report's figures out, Walmart's and Rubrik's Q3 FY2027).
- Each line is read only from its stored source (owner/sources.py), by code, never by AI; a line without a source, or
  one only a person can read (a figure in prose), goes to the hand-reading queue.
- A figure is verified only when its source gives one figure and its breakdown adds up to its total; else it is held
  with the reason. A basis change (a new member, a breakdown line missing, parts no longer adding up, the table gone or
  rescaled, a year-ago column restating a stored figure: owner/restated.py) builds nothing for that table: it goes to
  the hand pass. A release total holding rows no line stores ties with them added (owner/remainder.py); one missing is a change.
- A line missing from the filing is flagged, never marked N/A. Only the newest period's release figures may be replaced,
  by its 10-Q/10-K where the two differ, with a note.
- A 10-K adds the year's FY rows and Q4 = FY less the Q3 report's nine months; a balance (backlog) is read at year end.
- A foreign filer's interim 6-K report is its quarter's report (a line's `interim` source, else its `report`), and
  its Q3 one gives Q4's nine months. A line read only from a report waits for it only where one will come (a 10-Q
  after its 8-K, a 20-F after the fourth quarter's 6-K, a filer's interim 6-K report); otherwise it is read by hand.
- A half-year line (stored sub-annual rows H1/H2: BHP) is never read for a quarter. Its half-year report (a 6-K without
  XBRL) queues H1 by hand; its annual report adds FY from its source and H2 = FY less the stored H1 (none: H2 by hand).
- Each figure is checked against its line before it stands (owner/validate.py): a stored source whose row is a per-share
  figure or share count, of another unit, named for another line, read at a scale the table does not state, or giving a
  dash, is held with the reason; so is a line reading the very cell another line reads in the same filing (SNOW's two
  customer counts from its EPS row, Q3 FY2027). A source stored before these checks cannot write unchecked.
- A reorganized table whose spec records the old lines it replaced (names.<group>.replaced, owner/replaced.py): a new
  filing's year-ago column fills the new lines for a period the old lines still hold, and the old figures are retired.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable

from ..documents.document import Document
from ..domain.derivation import less, rounded
from ..sources.base import FilingRef
from .halves import HalfYears, _merged
from .line_cadence import metric_year_ends, quarterly_line_keys
from .printed_fourth import PrintedFourths
from .read_evidence import ReadEvidence
from .year_rows import YearRows
from .periods import (_NEXT_QUARTER, _QUARTERS, _SAME_PERIOD, FilingOutcome, HandRead, OwnerPlan, Period,
                      Reading, _Docs, _day, derived_inputs, differs, differs_from_printed, is_interim, period_kind, report_source, table_read)
from .remainder_line import RemainderLines
from .replaced import Reprints
from .restated import RestatedComparatives
from .resolve import MANY, NONE, ONE, Fact, Found, fiscal_label, new_members, resolve_table, resolve_xbrl
from .sources import LineMapping, OwnerSources, TableSource, TextSource, XbrlSource, parse_sources
from .text_source import enabled_text, read_text, text_hand_reason, text_problems, text_readings
from .totals import GroupTotals, mismatch, tied, unless_tied_zero
from .validate import ZERO, check, same_period_rows, shared_cells

OWNER_MODEL = "owner"
CODE_NOTE = "read by code from the owner's line sources (no AI)"
_DONE = {"processed", "needs_review", "skipped"}
# Foreign filer 6-Ks that are neither results nor reports: recorded for Review, re-checked each run.
NOT_RESULTS = "owner-locked refresh: a 6-K that is not its quarter's results or report, read by code (no AI)"
_CURRENT = timedelta(days=200)  # a line with no figure this long before the newest quarter has stopped reporting
_YEAR_END = timedelta(days=400)  # the same for a line read at year end only: its newest figure is a year old by its Q4


def is_owner_spec(spec: dict | None) -> bool:
    return bool(spec) and spec.get("model") == OWNER_MODEL


@dataclass
class OwnerLine:
    group: str
    kpi: str
    template: dict  # its newest owner-decided row: labels, order, unit and currency as the owner left them
    last_end: date

    @property
    def key(self) -> str:
        return f"{self.group}.{self.kpi}"

    @property
    def breakdown(self) -> bool:
        return self.template.get("group_kind") == "revenue_breakdown"

    @property
    def cadence(self) -> str:  # from its newest stored row: "quarter", "half" or (an annual-only line) "fy"
        return period_kind(self.template["fiscal_period"])


class OwnerRefresh(HalfYears, Reprints, RestatedComparatives, GroupTotals, PrintedFourths, YearRows, ReadEvidence, RemainderLines):
    """Plans the rows, hand-reading entries and filing records one run adds for an owner-built company. Reads nothing
    itself: `facts` and `document` give a filing's XBRL facts and parsed document (None when unreadable)."""

    def __init__(self, symbol: str, spec: dict, values: list[dict], filings: dict, *,
                 facts: Callable[[FilingRef], list[Fact] | None], document: Callable[[FilingRef], Document | None],
                 rejected: set[tuple] = frozenset(), capture: Callable | None = None, mappings: dict | None = None,
                 registry=None):
        self.symbol, self.spec, self.filings, self.rejected = symbol, spec, filings, set(rejected)
        self._capture = capture  # the bytes each filing was read from (steps/owner_inputs.py), for evidence; None: none
        self._mappings = dict(mappings or {})  # the backend's mapping_ref per line (l5_slots owner_mappings)
        self.values = [v for v in values if v.get("validation_status") != "rejected"]
        self.sources, self.sources_problem = parse_sources(spec.get("sources"))
        self._base_sources, self.registry_held = self.sources, {}
        self._registry_resolver = registry if hasattr(registry, "resolve_for_period") else None
        if registry is not None and self._registry_resolver is None:
            from ..mappings.owner_path import resolve_owner_sources
            resolved = resolve_owner_sources(self.sources, registry)
            self.sources, self.registry_held = resolved.sources, resolved.held
        self._facts, self._document = facts, document
        # Groups whose owner rows carry the total they add up to: a new figure there stands only once tied to one.
        self._totalled = {v["group_key"] for v in self.values if v.get("owner_decision")
                          and isinstance(v.get("locator"), dict) and v["locator"].get("total") is not None}
        self._fact_cache: dict[str, list[Fact] | None] = {}
        self._doc_cache: dict[str, Document | None] = {}
        self._suspect: dict[str, str] = {}
        self._printed_holds: dict[str, str] = {}
        self._printed_kept: dict[str, str] = {}
    def lines(self, annual: bool = False) -> dict[str, OwnerLine]:
        """The owner's lines: every (group, KPI) with an owner-decided quarter (or, `annual`, with owner-decided FY rows and
        no quarters: Dell's revenue by country, which only its 10-K gives). Nothing else is ever written to."""
        quarterly = quarterly_line_keys(self.values)  # a line with quarters long ago and years since is annual
        lines: dict[str, OwnerLine] = {}
        for value in self.values:
            key = f"{value['group_key']}.{value['kpi_key']}"
            if not value.get("owner_decision") or (value["fiscal_period"] == "FY") != annual or (annual and key in quarterly):
                continue
            end = _day(value["period_end"])
            if key not in lines or end > lines[key].last_end:
                lines[key] = OwnerLine(value["group_key"], value["kpi_key"], dict(value), end)
        return lines

    def current_lines(self, cadence: str | None = None, year_end: bool = False) -> dict[str, OwnerLine]:
        """The owner's lines still reporting: a figure, or a metric's year, within about two quarters of the newest (Dell's
        VMware, spun off in 2021, is history). `cadence` keeps the quarterly or half-year lines only, each against its own
        newest. `year_end` keeps too a line read at year end only (`year_end_only`) with a figure within about a year."""
        # A line a reorganization replaced (owner/replaced.py) gets no new period: its replacing lines do.
        gone = {(entry.group, kpi) for entries in self.replaced.values() for entry in entries for kpi in entry.lines}
        lines = {key: line for key, line in self.lines().items() if (cadence is None or line.cadence == cadence)
                 and (line.group, line.kpi) not in gone}
        if not lines:
            return {}
        newest = max(line.last_end for line in lines.values())
        years = metric_year_ends(self.values, self.sources)
        return {key: line for key, line in lines.items() if max(line.last_end, years.get(key, line.last_end)) >= newest - _CURRENT
                or (year_end and self.year_end_only(line) and line.last_end >= newest - _YEAR_END)}

    def year_end_only(self, line: OwnerLine) -> bool:
        """Whether the line is given at year end alone: its newest two stored quarters are Q4 (VEEV's and OKTA's customer counts)."""
        quarters = sorted((str(row["period_end"]), row["fiscal_period"]) for row in self.values if row["group_key"] == line.group
                          and row["kpi_key"] == line.kpi and row["fiscal_period"] in _QUARTERS and row.get("value") is not None)
        return {period for _, period in quarters[-2:]} == {"Q4"}

    def _asked(self, line: OwnerLine, period: Period, duration: str) -> bool:
        return period.fiscal_period == "Q4" or duration != "quarter" or not self.year_end_only(line)

    def _rows_in(self, fiscal_year: str, fiscal_period: str, lines: dict[str, OwnerLine]) -> dict[str, dict]:
        return {f"{v['group_key']}.{v['kpi_key']}": v for v in self.values if v["fiscal_year"] == fiscal_year
                and v["fiscal_period"] == fiscal_period and f"{v['group_key']}.{v['kpi_key']}" in lines}

    def _latest(self, lines: dict[str, OwnerLine]) -> Period | None:
        quarters = [v for v in self.values if v["fiscal_period"] in _QUARTERS and f"{v['group_key']}.{v['kpi_key']}" in lines]
        if not quarters:
            return None
        newest = max(quarters, key=lambda v: (_day(v["period_end"]), v["fiscal_year"], v["fiscal_period"]))
        return Period(str(newest["fiscal_year"]), newest["fiscal_period"], _day(newest["period_end"]))

    def _pending(self, ref: FilingRef) -> bool:
        stored = self.filings.get(ref.accession)
        return (not stored or stored.get("status") not in _DONE
                or (stored.get("status") == "skipped" and NOT_RESULTS in (stored.get("notes") or [])))

    # --- the run ----------------------------------------------------------------------------------------------------

    def _clusters(self, reports: list[FilingRef], releases: list[FilingRef]) -> list[list[FilingRef]]:
        """The run's new filings, grouped by the period they end."""
        candidates = sorted((ref for ref in [*releases, *reports] if ref.period_end and self._pending(ref)),
                            key=lambda ref: (ref.period_end, ref.role != "earnings_release", ref.filed))
        clusters: list[list[FilingRef]] = []
        for ref in candidates:
            if clusters and abs(ref.period_end - clusters[-1][0].period_end) <= _SAME_PERIOD:
                clusters[-1].append(ref)
            else:
                clusters.append([ref])
        return clusters

    def plan(self, reports: list[FilingRef], releases: list[FilingRef]) -> OwnerPlan:
        plan = OwnerPlan()
        lines = self.lines()
        quarterly = {key: line for key, line in lines.items() if line.cadence == "quarter"}
        halves = {key: line for key, line in lines.items() if line.cadence == "half"}
        latest = self._latest(quarterly)
        if self.sources_problem:
            plan.log.append(f"{self.symbol}: {self.sources_problem}; every line goes to the hand-reading queue")
        if latest is None and not halves:
            plan.log.append(f"{self.symbol}: owner-built list with no owner-decided quarter; nothing to add to")
            return plan
        if latest is not None:
            self._plan_quarters(plan, reports, releases, quarterly, latest)
        if halves:
            # Lines the annual report alone gives go with the half-year lines' year when no quarterly line reads it.
            self._plan_halves(plan, reports, releases, halves, with_annual=latest is None)
            plan.filings = _merged(plan.filings)
        self._retirements(plan, {ref.accession: ref for ref in [*reports, *releases]})
        return plan

    def _plan_quarters(self, plan: OwnerPlan, reports: list[FilingRef], releases: list[FilingRef],
                       lines: dict[str, OwnerLine], latest: Period) -> None:
        current = self.current_lines("quarter")
        fourth = self.current_lines("quarter", year_end=True)  # a fourth quarter's: with the year-end-only lines
        for cluster in self._clusters(reports, releases):
            docs = _Docs(release=next((r for r in reversed(cluster) if r.role == "earnings_release"), None),
                         report=next((r for r in reversed(cluster) if r.role == "periodic_report"), None))
            end = docs.newest().period_end
            if end < latest.end - _SAME_PERIOD:
                for ref in cluster:
                    plan.filings.append(FilingOutcome(ref, "processed", [
                        "owner-built period: the owner-locked refresh leaves it as the owner built it"], period_end=ref.period_end))
                continue
            if abs(end - latest.end) <= _SAME_PERIOD:
                period = Period(latest.fiscal_year, latest.fiscal_period, latest.end)
            elif _NEXT_QUARTER[0] <= (end - latest.end).days <= _NEXT_QUARTER[1]:
                period = latest.following(end)
            else:
                reason = (f"the filing's period ends {end.isoformat()}, not the quarter after {latest.label} "
                          f"({latest.end.isoformat()}): a quarter is missing or the fiscal calendar changed")
                plan.hand.append(HandRead("", "", "", "", end.isoformat(), "gap", reason, docs.newest().accession,
                                          docs.newest().source_url))
                for ref in cluster:
                    plan.filings.append(FilingOutcome(ref, "needs_review", [f"owner-locked refresh: {reason}"], period_end=end))
                continue
            if docs.report is None and docs.release is not None and docs.release.form.upper() == "6-K":
                docs.report_expected = period.fiscal_period == "Q4" or any(is_interim(r) for r in reports)
            if period.fiscal_period == "Q4" and docs.annual:
                q3 = self._rows_in(period.fiscal_year, "Q3", lines)
                q3_end = max((_day(v["period_end"]) for v in q3.values()), default=None)
                docs.nine_months = next((r for r in reports if r.role == "periodic_report" and q3_end and r.period_end
                                         and abs(r.period_end - q3_end) <= _SAME_PERIOD), None)
                if docs.release is None and docs.report.period_end:
                    # The release was read in an earlier run: the fourth quarter and the year are printed in it still.
                    docs.printed = next((r for r in reversed(releases) if r.role == "earnings_release" and r.period_end
                                         and abs(r.period_end - docs.report.period_end) <= _SAME_PERIOD), None)
            self._period(plan, period, docs, fourth if period.fiscal_period == "Q4" else current)
            if period.end > latest.end:
                latest = period

    def _period(self, plan: OwnerPlan, period: Period, docs: _Docs, lines: dict[str, OwnerLine]) -> None:
        if self._registry_resolver is not None:
            r = self._registry_resolver.resolve_for_period({"fiscal_year": period.fiscal_year, "fiscal_period": period.fiscal_period}, self._base_sources)
            self.sources, self.registry_held = r.sources, r.held
        start = (len(plan.rows), len(plan.hand))
        existing = self._rows_in(period.fiscal_year, period.fiscal_period, lines)
        readonly = any(row.get("owner_decision") for row in existing.values())
        readings = {key: self._quarter(line, period, docs) for key, line in lines.items()}
        if docs.report is None:
            dates = [r.found.locator["column_date"] for got in readings.values() for r in got if r.found.locator.get("column_date")]
            if dates:
                period = Period(period.fiscal_year, period.fiscal_period, _day(max(set(dates), key=dates.count)))
        waiting = self._settle(plan, period, readings, lines, existing, readonly, docs, "quarter")
        self._reprint(plan, period, docs, lines, "quarter")
        if docs.annual and docs.report.period_end:
            year = Period(period.fiscal_year, "FY", docs.report.period_end)
            if self._registry_resolver is not None:
                r = self._registry_resolver.resolve_for_period({"fiscal_year": year.fiscal_year, "fiscal_period": "FY"}, self._base_sources)
                self.sources, self.registry_held = r.sources, {**self.registry_held, **r.held}
            fy_existing = self._rows_in(year.fiscal_year, "FY", lines)
            annual = {key: line for key, line in self.lines(annual=True).items()
                      if line.last_end >= year.end - timedelta(days=400)}
            fy_lines = self._year_lines(lines, annual)
            fy_readings = {key: self._year(line, year, docs) for key, line in fy_lines.items()}
            self._settle(plan, year, fy_readings, fy_lines, fy_existing,
                         any(row.get("owner_decision") for row in fy_existing.values()), docs, "fy", quiet=set(lines) - set(fy_lines))
            self._year_end_rows(plan, period, year, lines, existing, start)
            self._reprint(plan, year, docs, fy_lines, "fy")
        rows, hand = len(plan.rows) - start[0], len(plan.hand) - start[1]
        held = sum(1 for row in plan.rows[start[0]:] if row["validation_status"] == "needs_review")
        notes = [f"owner-locked refresh, {period.label}: {rows} figures written ({held} held), {hand} to read by hand",
                 *(["the period is owner-decided: its figures were kept, only lines with no figure were filled"] if readonly else []),
                 *([f"{len(waiting)} lines wait for the {period.label} report: {', '.join(sorted(waiting))}"] if waiting else [])]
        refs = [ref for ref in (docs.release, docs.report) if ref is not None]
        for ref in refs:
            plan.filings.append(FilingOutcome(ref, "needs_review" if hand or held else "processed", notes,
                                              period.fiscal_year, period.fiscal_period, period.end))
        plan.log.append(f"{self.symbol}: {notes[0]}")

    # --- reading one line -------------------------------------------------------------------------------------------

    def _facts_of(self, ref: FilingRef) -> list[Fact] | None:
        if ref.accession not in self._fact_cache:
            self._fact_cache[ref.accession] = self._facts(ref)
        return self._fact_cache[ref.accession]

    def _doc_of(self, ref: FilingRef) -> Document | None:
        if ref.accession not in self._doc_cache:
            document = self._document(ref)
            if document is not None:
                document.set_period(ref.period_end, annual=ref.form.startswith(("10-K", "20-F", "40-F")))
            self._doc_cache[ref.accession] = document
        return self._doc_cache[ref.accession]

    def _read(self, source, ref: FilingRef, end: date, duration: str, origin: str, period=None) -> Reading:
        if isinstance(source, TextSource):  # a sentence (owner/text_source.py), read only once its replay passed
            got = read_text(self._doc_of(ref), source, (period.fiscal_year, period.fiscal_period) if period else None)
            return Reading(got.found, origin, ref, f"{ref.form} {ref.accession}, "
                           f"{source.where}", got.step, source)
        if isinstance(source, XbrlSource):
            facts = self._facts_of(ref)
            found = (Found(NONE, reason="the report has no XBRL", basis=True) if facts is None
                     else resolve_xbrl(facts, source, end, duration))
            where = f"{ref.form} {ref.accession} XBRL {'/'.join(source.concepts)} [{', '.join(source.members.values()) or 'no dimension'}]"
            return Reading(found, origin, ref, where, float(found.locator.get("precision") or 1.0), source)
        found = resolve_table(self._doc_of(ref), source, end, duration, label=fiscal_label(end, duration, self.values))
        where = (f"{ref.form} {ref.accession}, table under {source.anchor!r}, row "
                 f"{found.locator.get('row_label') or source.row!r}, column {found.locator.get('header') or '?'!r}")
        return Reading(found, origin, ref, where, source.scale, source)

    def _quarter(self, line: OwnerLine, period: Period, docs: _Docs) -> list[Reading]:
        """The line's readings for the quarter, the filing of record (the report) last."""
        mapping = self.sources.line(line.group, line.kpi)
        if mapping is None:
            return []
        sentence = lambda text, ref, side: self._read(text, ref, period.end, "quarter", side, period)  # noqa: E731
        out = text_readings(mapping, docs, "release", sentence)
        if docs.release is not None and mapping.release is not None:
            out.append(self._read(mapping.release, docs.release, period.end, "quarter", "release"))
        source = report_source(mapping, docs.report)
        if docs.report is not None and source is not None:
            # A figure over its own span (Dollar Tree's sales per square foot, the 52 weeks to the quarter's end) is read
            # as it stands, like a balance.
            balance = mapping.balance or getattr(source, "instant", False) or getattr(source, "span", None) is not None
            if not docs.annual or balance:
                out.append(self._year_end(source, period, docs) if docs.annual else
                           self._read(source, docs.report, period.end, "quarter", "report"))
            elif not self._adds_up(line):
                # A share, a rate or a count at period end is no sum: the year's 61.4% less nine months' is no fourth
                # quarter, nor is MGM's year ADR less its nine months' ADR ($1). A person reads it.
                out.append(Reading(Found(NONE, reason="a figure that does not add up over quarters has no fourth quarter "
                                                      "as the year less nine months"),
                                   "derived", docs.report, f"{docs.report.form} {docs.report.accession}"))
            else:
                out.append(self._fourth(mapping, period, docs))
        return out + text_readings(mapping, docs, "report", sentence)

    def _fourth(self, mapping: LineMapping, period: Period, docs: _Docs) -> Reading:
        """Q4 = the 10-K's year less the Q3 report's nine months (a foreign filer's: its Q3 interim 6-K report's)."""
        year = self._read(mapping.report, docs.report, docs.report.period_end, "fy", "report")
        nine_source = report_source(mapping, docs.nine_months) if docs.nine_months is not None else None
        if docs.nine_months is None or nine_source is None:
            return Reading(Found(NONE, reason="the year's Q3 report is not listed, so its nine months cannot be read"),
                           "derived", docs.report, year.where)
        nine = self._read(nine_source, docs.nine_months, docs.nine_months.period_end, "ytd", "report")
        where = f"{year.where} less nine months from {nine.where}"
        if year.found.status != ONE or nine.found.status != ONE:
            bad = year.found if year.found.status != ONE else nine.found
            # A year or nine months with two different figures gives no fourth quarter, not a held one: it has no figure
            # of its own to show (a held row reads its first candidate).
            return Reading(Found(NONE, reason=f"Q4 not derived: {bad.reason}", basis=bad.basis), "derived", docs.report, where)
        value = rounded(less(year.found.value, [nine.found.value]), 2)  # FY - 9M (domain/derivation.py)
        return Reading(Found(ONE, value, locator={"fy": year.found.value, "nine_months": nine.found.value, "fy_source": year.found.locator,
                                                  "nine_months_source": nine.found.locator, "derived_from": derived_inputs(period.fiscal_year, year, nine, docs)}),
                       "derived", docs.report, where, year.scale, inputs=(("FY", year), ("9M", nine)))

    # --- settling a period ------------------------------------------------------------------------------------------

    def _settle(self, plan: OwnerPlan, period: Period, readings: dict[str, list[Reading]], lines: dict[str, OwnerLine],
                existing: dict[str, dict], readonly: bool, docs: _Docs, duration: str, quiet: set[str] = frozenset()) -> set[str]:
        """Settles the period's lines; returns those waiting for its report."""
        def hand(group, kpi, kind, reason, ref=None):
            ref = ref or docs.newest()
            plan.hand.append(HandRead(group, kpi, period.fiscal_year, period.fiscal_period, period.end.isoformat(),
                                      kind, reason, ref.accession, ref.source_url))

        chosen: dict[str, Reading] = {}
        missing: dict[str, tuple[str, bool]] = {}  # why, and whether it is the document's (a basis change)
        waiting: set[str] = set()  # lines whose source is in a filing not here yet (the report after its release)
        unread: set[str] = set()  # lines whose only source is a report that never comes for this period: read by hand
        for key, line in lines.items():
            mapping = self.sources.line(line.group, line.kpi)
            if self._is_remainder(line):  # worked out below, once the table's other lines are read
                continue
            if mapping is None or (mapping.release is None and mapping.report is None and mapping.interim is None
                                   and enabled_text(mapping) is None):
                # A quarterly line's own quarter queues it once; its FY row then waits with it. A line read at year end
                # only is asked for in a fourth quarter alone.
                if key not in existing and key not in quiet and self._asked(line, period, duration):
                    reason = text_hand_reason(mapping)
                    hand(line.group, line.kpi, "hand" if mapping and (mapping.hand or mapping.text) else "unmapped",
                         f"{reason}: read {line.template.get('kpi_label') or line.kpi} for {period.label} by hand")
                continue
            got = readings.get(key) or []
            usable = [reading for reading in got if reading.found.status != NONE]
            if usable:
                chosen[key] = usable[-1]  # the report, the filing of record, over its release
            elif not self._asked(line, period, duration):
                continue  # given at year end alone: another quarter's filing leaves it out, no change of layout
            elif got and duration == "fy" and mapping.report is None and mapping.release is not None:
                # A line read only from releases whose Q4 release does not print the year: the 10-K has it, a person reads it.
                if key not in existing:
                    hand(line.group, line.kpi, "missing", f"FY not printed in release; read the 10-K for "
                         f"{line.template.get('kpi_label') or line.kpi} for {period.label} ({'; '.join(r.found.reason for r in got)})")
            elif got:
                missing[key] = ("; ".join(r.found.reason for r in got), any(r.found.basis for r in got))
            elif docs.report is None and not docs.report_expected:
                # Read only from a report, and none comes for this quarter (a foreign filer's results 6-K alone): not left
                # waiting where nothing would ever read it.
                unread.add(key)
                if key not in existing and key not in quiet:
                    hand(line.group, line.kpi, "hand", f"its source is the quarter's report, and none is filed for "
                         f"{period.label}: read {line.template.get('kpi_label') or line.kpi} by hand")
            elif docs.report is not None and report_source(mapping, docs.report) is None and mapping.release is None:
                # Its source is in neither this period's report nor a release (RBC's efficiency ratio is in interim reports
                # only): by hand, and it holds none of the group's other lines.
                if key not in existing and key not in quiet:
                    hand(line.group, line.kpi, "hand", f"its source is not in this period's report ({docs.report.form}) "
                         f"nor in a release: read {line.template.get('kpi_label') or line.kpi} for {period.label} by hand")
            else:
                waiting.add(key)
        applied, self._printed_holds, kept = self._printed_fourths(period, docs, chosen, lines, duration)
        chosen.update(applied)
        self._printed_kept = {**self._printed_kept, **{f"{period.label} {k}": v for k, v in kept.items()}}
        self._remainder_lines(period, docs, lines, chosen, missing, waiting, duration)
        self._suspect = self._checked(lines, chosen)
        for group in sorted({line.group for line in lines.values()}):
            members = {key: line for key, line in lines.items() if line.group == group
                       and (key in chosen or key in missing or key in waiting or key in unread)}
            if any(key in chosen or key in missing for key in members):
                self._group(plan, period, group, members, chosen, missing, waiting, existing, readonly, docs, duration, hand,
                            readings, unread)
        return waiting

    def _checked(self, lines: dict[str, OwnerLine], chosen: dict[str, Reading]) -> dict[str, str]:
        """Lines whose figure is held because its source fails owner/validate.py's checks, or because it reads the very
        cell another line reads (two lines whose stored figures differ cannot be one cell), each with why."""
        held: dict[str, str] = {}
        for key, reading in chosen.items():
            line, mapping = lines[key], self.sources.line(lines[key].group, lines[key].kpi) or LineMapping()
            source = reading.source if reading.source is not None else (mapping.report if reading.origin == "derived" else None)
            if source is None:
                continue
            document = self._doc_of(reading.ref) if isinstance(source, TableSource) and reading.source is not None \
                and reading.ref is not None else None
            if problems := (text_problems(line.template, source, reading.found) if isinstance(source, TextSource) else
                            check(line.template, source, reading.found if reading.source is not None else None, document,
                                  mapping.named)):
                held[key] = f"held: the line's stored source fails its check ({'; '.join(problems)})"
        for key, other in shared_cells({key: r for key, r in chosen.items() if r.origin != "derived"}).items():
            mine, theirs = same_period_rows(self.values, lines[key], lines[other])
            if (key not in held or held[key].endswith(f"({ZERO})")) and differs(float(mine.get("value") or 0), float(theirs.get("value") or 0)):
                held[key] = (f"held: {key} and {other} read the same cell ({chosen[key].where}), and their stored figures "
                             "differ: one source is not its line's")
        return held

    def _group(self, plan, period, group, members, chosen, missing, waiting, existing, readonly, docs, duration, hand,
               readings_of, unread=frozenset()) -> None:
        breakdown = next(iter(members.values())).breakdown
        basis = [f"{key}: {chosen[key].found.reason}" for key in members if key in chosen and chosen[key].found.basis]
        basis += [f"{key}: {missing[key][0]}" for key in members if key in missing and missing[key][1]]
        if breakdown:
            basis += [f"{key} is missing from the filing ({missing[key][0]})" for key in members
                      if key in missing and not missing[key][1]]
        if basis := basis + self._restated(period, members, chosen, duration):  # a restated year-ago column
            if not readonly or any(key not in existing for key in members):
                hand(group, "", "basis", f"basis change, nothing built for {group} in {period.label}: " + "; ".join(basis))
            return
        parts = [chosen[key] for key in members if key in chosen]
        origin = parts[0].origin if parts else "report"
        tie, held_why, total = None, None, None
        if any(reading.found.status == MANY for reading in parts):
            held_why = "held: a line of this table matches more than one figure, so the table is not tied"
        elif why := self._awaited(group, breakdown, waiting & set(members), unread & set(members)):
            held_why = why
        else:
            printed = any(reading.fourth is not None for reading in parts)
            total = (self._printed_total(group, period, docs, chosen, duration) if printed
                     else self._total(group, origin, period, docs, chosen, duration))
            # Members no line maps are a basis change only where nothing else proves the lines whole: an owner list is
            # often a chosen part of what the filer tags (AbbVie's products by region), and lines that add up to their
            # total leave nothing out.
            new = self._new_members(group, members, docs, period, duration) if total is None else []
            if new:
                if not readonly or any(key not in existing for key in members):
                    hand(group, "", "basis", f"basis change, nothing built for {group} in {period.label}: the filing tags "
                         f"members no line maps, and no total ties the lines: {', '.join(new[:6])}")
                return
            if total is None:
                held_why = ("held: no total is mapped for this breakdown, so its lines cannot be tied"
                            if breakdown and group in self._totalled else None)
            elif total.found.status != ONE and not total.remainder_problem:
                held_why = f"held: the total could not be read ({total.found.reason}), so the lines are not tied"
            else:
                # A remainder row missing or ambiguous leaves nothing to tie to: the table waits for a person.
                if why := total.remainder_problem or mismatch(sum(r.found.value for r in parts), parts, total):
                    if not readonly or any(key not in existing for key in members):
                        hand(group, "", "basis", f"basis change, nothing built for {group} in {period.label}: {why}")
                    return
                tie = total.found.value
        for key, line in members.items():
            if key in waiting or key in unread:
                continue
            label = line.template.get("kpi_label") or line.kpi
            stored = existing.get(key)
            if key in missing:
                if stored is None and self._asked(line, period, duration):
                    hand(line.group, line.kpi, "missing", f"{label} is not in the filing where its source points "
                         f"({missing[key][0]}); read it by hand or mark it not reported")
                continue
            reading = chosen[key]
            if key in self._printed_holds:
                hand(line.group, line.kpi, "differs", f"{self._printed_holds[key]} ({reading.where})", reading.ref)
                continue
            line_held = held_why or unless_tied_zero(self._suspect.get(key), tie, parts, total)
            if tie is None and line_held is None:
                # With no total to tie to, a release and a report that disagree prove neither.
                others = [r for r in readings_of.get(key, []) if r is not reading and r.found.status == ONE
                          and not (reading.fourth is not None and r.origin == "derived")]  # FY less nine months: checked already
                if reading.found.status == ONE and any(differs(r.found.value, reading.found.value) for r in others):
                    line_held = (f"held: the release gives {others[0].found.value:,.0f}, the report "
                                 f"{reading.found.value:,.0f}, and no total ties either")
            if stored is not None and (readonly or stored.get("owner_decision")):
                if (reading.found.status == ONE and differs_from_printed(reading.found.value, stored)
                        and not self._printed_fourth_stands(reading, stored)):
                    hand(line.group, line.kpi, "differs", f"{reading.where} gives {reading.found.value:,.0f}; the "
                         f"owner-decided figure is {float(stored['value']):,.0f}", reading.ref)
                continue
            if readonly and (reading.found.status != ONE or line_held):
                # A line the owner-decided period has no figure for is filled only when its figure is verified.
                why = line_held or reading.found.reason or "its source gives more than one figure"
                hand(line.group, line.kpi, "missing", f"the owner-decided {period.label} has no figure for {label}; "
                     f"{reading.where} gives one, not verified ({why})", reading.ref)
                continue
            if stored is not None and not self._gives_way(stored, reading, docs):
                continue
            if (line.group, line.kpi, period.fiscal_year, period.fiscal_period) in self.rejected:
                hand(line.group, line.kpi, "differs", f"the owner rejected the {period.label} figure for {label} before; "
                     f"{reading.where} gives {reading.found.value if reading.found.value is not None else '?'}", reading.ref)
                continue
            self._add_row(plan, tied(self._row(line, period, reading, stored, tie, line_held), total), line, reading)

    def _gives_way(self, stored: dict, reading: Reading, docs: _Docs) -> bool:
        """Whether a figure this refresh stored earlier for the newest period gives way to this reading: only a release's,
        to its report, where the two differ, or where the report ties a figure the release left held."""
        release = (self.filings.get(stored.get("source_accession")) or {}).get("document_role") == "earnings_release" or (
            docs.release_of_year is not None and stored.get("source_accession") == docs.release_of_year.accession)
        if release and reading.fourth is not None and reading.found.status == ONE:
            # The release's printed fourth quarter, read again beside its report: it stands, tied now if it was held.
            return differs(reading.found.value, float(stored["value"])) or stored.get("validation_status") == "needs_review"
        if not (release and reading.origin in ("report", "derived") and reading.found.status == ONE):
            return False
        return differs(reading.found.value, float(stored["value"])) or stored.get("validation_status") == "needs_review"

    def _new_members(self, group, members, docs, period, duration) -> list[str]:
        if docs.report is None:
            return []
        sources = [source for key in members if (m := self.sources.lines.get(key))
                   and isinstance(source := report_source(m, docs.report), XbrlSource) and not source.instant]
        facts = self._facts_of(docs.report) if sources else None
        if not facts:
            return []
        span = "fy" if docs.annual else "quarter"
        end = docs.report.period_end if docs.annual else period.end
        return new_members(facts, sources, self.sources.group(group).known_members, end, span)

    def _row(self, line: OwnerLine, period: Period, reading: Reading, stored: dict | None, total: float | None,
             held_why: str | None) -> dict:
        found, template, ref = reading.found, line.template, reading.ref
        held = found.status == MANY or held_why is not None
        notes = [f"{CODE_NOTE}: {period.label} from {reading.where}"]
        if reading.worked_out:
            notes = [f"{CODE_NOTE}: {period.label}, printed by no filing, is {reading.where}"]
        elif reading.origin == "derived" and period.fiscal_period == "H2":
            notes = [f"{CODE_NOTE}: H2 {period.fiscal_year} = FY {period.fiscal_year} ({ref.form}) less H1 "
                     f"{period.fiscal_year} (stored): {reading.where}"]
        elif reading.origin == "derived":
            notes = [f"{CODE_NOTE}: Q4 {period.fiscal_year} = FY {period.fiscal_year} (10-K) less nine months (Q3 report): "
                     f"{reading.where}"]
        if reading.fourth is not None:
            notes.append(f"{period.label} as the release prints it: FY less nine months gives {reading.fourth}, "
                         + ("the year and the nine months being on different bases (a re-based line)" if reading.rebased else "within rounding"))
        if found.status == MANY:
            notes.append(f"held: {found.reason}")
        elif held_why:
            notes.append(held_why)
        if stored is not None:
            notes.append(f"replaces the earnings release's {float(stored['value']):,.0f}: the report gives {found.value:,.0f}")
        value = found.value if found.status == ONE else found.candidates[0]
        method = "derived" if reading.origin == "derived" or reading.worked_out else "xbrl" if "XBRL" in reading.where else (
            template.get("method") if template.get("method") not in ("xbrl", "derived", None) else "ai")
        locator = {**found.locator, "source": "owner_sources", **({"total": total} if total is not None else {}),
                   **({"fy_less_nine_months": reading.fourth} if reading.fourth is not None else {}),
                   **(table_read(reading, self._doc_of(ref)) if isinstance(reading.source, TableSource) and ref else {})}
        return {
            "symbol": self.symbol, "group_key": line.group, "kpi_key": line.kpi, "fiscal_year": period.fiscal_year,
            "fiscal_period": period.fiscal_period, "period_end": period.end.isoformat(),
            "group_label": template.get("group_label"), "group_kind": template.get("group_kind"),
            "group_order": template.get("group_order"), "kpi_label": template.get("kpi_label"),
            "kpi_order": template.get("kpi_order"), "unit": template.get("unit"), "currency": template.get("currency"),
            "value": value, "method": method, "validation_status": "needs_review" if held else "verified",
            "reconciliation_error_pct": None, "notes": notes, "source_accession": ref.accession,
            "source_url": ref.source_url, "filed_at": ref.filed.isoformat(), "locator": locator,
        }

