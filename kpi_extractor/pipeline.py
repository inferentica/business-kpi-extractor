"""One company end to end: XBRL breakdowns, the KPI list, earnings documents, the list's upkeep, then derived periods.

AI decides and points; code reads and proves. Every AI answer is checked before it changes anything stored:
- Flash reads each earnings document. When its reading matches where each KPI was found last quarter and every check
  passes, it stands. Otherwise the reasoning reader reads the document independently and values stand only where the two agree or
  where the reasoning reader's review picks one of the two readings.
- The reasoning reader picks the rows of an XBRL breakdown the rules cannot reconcile; the rows must add up to reported revenue.
- The reasoning reader explains a flagged jump; the explanation counts only with a quote found in the document.
- The reasoning reader audits each new quarter against the KPI list and may add KPIs or retire ones no longer reported.
"""
from __future__ import annotations

import os
import re
import threading
import time
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta

from .sources.archive import Archive
from .ops.control import ControlError
from .documents.document import Document
from .owner.disclosures import RECAST_LOOKBACK, recast_checks
from .owner.finder import GapFinder, run_findings
from .owner.guard import NoAi
from .owner.foreign import interim_reviews, results_releases
from .owner.refresh import NOT_RESULTS, OwnerRefresh, is_owner_spec
from .domain.fiscal import with_first_year
from .sources import source as filing_source
from .sources.base import FilingRef, FilingSource
from .quality.metric_totals import unbalanced_quarters
from .quality.reasons import METRIC_TOTAL
from .ai import Spec
from .quality import list_checks
from .steps import left_out
from .steps.segment_eras import lines_outside_segment_eras
from .steps.shared import RecordBuilding, _folder, list_parents, only_adds
from .steps.loading import FilingLoading
from .steps.reports import ReportReading
from .steps.financial_statements import StatementReading
from .steps.chart_slides import ChartReading
from .steps.release_tables import ReleaseTableReading
from .steps.tagged_kpis import TaggedKpiReading
from .steps.listing_history import ListingHistory
from .steps.kpi_list import KpiListUpkeep
from .steps.release_flow import ReleaseFlow
from .steps.ai_reading import AiReading
from .steps.replay_reading import ReplayReading
from .steps.series_identity import SeriesIdentity
from .steps.locate_document import LocateDocument
from .steps.series_checks import SeriesChecks
from .steps.stated_figures import StatedFigures
from .steps.trace_links import TraceLinks
from .steps.publish import EvidencedReading, L5Publish, path_of
from .steps.publish_derived import owner_derived
from .steps.owner_inputs import OwnerInputs
from .steps.chart_evidence import ChartEvidence
from .steps.l5_evidence import AutomatedEvidence
from .steps.registry_stage import RegistryStage
from .store import CompanyStore, FilingReading

_PASSED_OVER = "not an earnings document: no exhibit, or furnished outside the weeks after a quarter end"
LOCK_WAITS, LOCK_WAIT_SECONDS = 20, 30
# Stamped on every periodic report read; a report read by an older reader is read again (from the archive, no AI)
# so a fix to the XBRL reader reaches the whole history.
# Reports parsed ahead of the one being read, and parsed reports kept in memory.
_READ_AHEAD = 3

@dataclass
class SymbolResult:
    symbol: str
    filings: int = 0
    values: int = 0
    needs_review: int = 0
    ai_calls: int = 0
    second_reads: int = 0
    # Why each second read was needed: period, annual, repeats_earlier, checks_failed, not_placed, missing_now, moved.
    second_read_reasons: dict = field(default_factory=dict)
    cache_waits: int = 0  # second readings that waited for the first's prompt to enter the cache
    # A first list before its draft audit added to it (the lists suite scores both), and the lines the audit added.
    draft_before_audit: list | None = None
    draft_audit_added: int = 0
    flash_only_reads: int = 0
    replayed_reads: int = 0
    replay_outcomes: dict = field(default_factory=dict)  # per group: "replayed", or why the AI read it
    rule_evidence: list = field(default_factory=list)  # learned rules' figures beside the AI's (ops/learned.py)
    # Breakdown years with a full year and three quarters but no fourth: surfaced in the run summary, never silent.
    q4_gaps: list[str] = field(default_factory=list)
    # A first list's lines none of its newest filings reports, moved to its Left out (quality/list_checks.py).
    lines_not_found: list = field(default_factory=list)
    skipped: bool = False
    # Values read from earnings documents that are not rejected, and how many of them are verified (shown to users).
    release_values: int = 0
    release_verified: int = 0
    # An owner-built company (owner/refresh.py): read by code from its lines' sources, and what it left to read by hand.
    owner_locked: bool = False
    hand_reads: int = 0
    gap_findings: int = 0
    # KPIs the list cap took off (operating metrics only), so a lost metric is never silent.
    trimmed_kpis: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    # What the run changed among the figures served (see CompanyStore.served_changes).
    served_changes: dict = field(default_factory=dict)



class SymbolPipeline(FilingLoading, ReportReading, StatementReading, ChartReading, ReleaseTableReading,
                     TaggedKpiReading, ListingHistory, KpiListUpkeep, ReleaseFlow, ReplayReading, LocateDocument, AiReading,
                     SeriesIdentity, SeriesChecks, StatedFigures, TraceLinks, RecordBuilding, L5Publish,
                     OwnerInputs, AutomatedEvidence, ChartEvidence, RegistryStage):
    """The run order, and every write of a step's rows: steps read through self.values and self.filings (read-only) and
    hand back what they want written."""

    def __init__(self, control, symbol: str, quarters: int, force: bool, today: date | None = None, log=print,
                 wait_for_lock: bool = False, report_quarters: int | None = None, source: FilingSource | None = None,
                 retrace: bool = False, reread: str | None = None, lists_only: bool = False,
                 draft_audit: bool | None = None, identity_proposer=None, identity_verifier=None):
        self.control = control
        self._identity_proposer = identity_proposer
        self._identity_verifier = identity_verifier
        # A new company's first list gets one additions-only audit (steps/kpi_list.py, p4-draftaudit): off until the
        # held-out lists show precision holds; the lists suite turns it on to measure it, KPI_DRAFT_AUDIT=1 elsewhere.
        self.draft_audit = os.environ.get("KPI_DRAFT_AUDIT") == "1" if draft_audit is None else draft_audit
        # An evaluation of KPI lists alone (evals/lists_eval.py): the run stops once the list is written.
        self.lists_only = lists_only
        # A selective re-read reads again only the filings its selector picks (ops/reread.py), and leaves the KPI list
        # as it is; a retrace is the selector for figures read before AI calls were traced.
        self.reread = reread or ("untraced" if retrace else None)
        # Where the company's filings come from (SEC EDGAR); every listing, download and XBRL read goes through it.
        self.source = source or filing_source()
        self._owner_text_cache: dict[str, list[str]] = {}
        self.symbol = symbol
        self.force = force
        self.quarters = quarters
        # Earnings releases cost AI to read, so they keep the run's window; 10-Qs and 10-Ks are read by code from XBRL
        # and may reach further back (report_quarters).
        self._today = today or date.today()
        self.since = (today or date.today()) - timedelta(days=92 * quarters + 120)
        self.reports_since = (today or date.today()) - timedelta(days=92 * max(quarters, report_quarters or 0) + 120)
        self.log = log
        self.result = SymbolResult(symbol)
        self.store = CompanyStore(control, symbol, self.result, log, getattr(self.source, "language", "en"))
        self.evidenced: list = []  # stored readings with v2 evidence (steps/publish.py), sent only with L5_PUBLISH_ENABLED
        self._l5_derived: list[dict] = []  # this run's derived rows, a derivation each where L5 knows the inputs
        self.names: dict = {}
        self._xbrl_cache: dict[str, Future] = {}
        self._xbrl_used: set[str] = set()
        self._archiving: list[Future] = []
        # Releases are read several at a time: state changes one reader at a time under this lock, and a reader lets go
        # of it only while it waits on the AI or a download (see _waiting).
        self._state = threading.Lock()
        self._local = threading.local()
        self._dead: set[str] | None = None  # groups not read this run (see _readable)
        self._newest_release: date | None = None
        self.archive: Archive | None = None
        self._archives: dict[int, Archive] = {}  # each filer's archive by its ID: the current one's and earlier ones'
        self._exhibits: dict[str, Future] = {}
        # Downloads and XBRL parsing start ahead of the filing being worked on.
        self._prefetch = ThreadPoolExecutor(max_workers=3)
        self._documents: dict[str, Document] = {}
        self._prompt_documents: dict[str, str] = {}
        # Locate's own document: the tables where each KPI sat last (steps.ai_reading._locate_document), the whole one
        # for a document whose first reading missed a KPI; and what each document's reading was last sent.
        self._narrowed: dict[str, str] = {}
        self._whole_documents: set[str] = set()
        self._sent_documents: dict[str, str] = {}
        self._curations: dict[tuple, list[str]] = {}
                # A Refresh waits for a run already working on the company instead of being skipped.
        self.wait_for_lock = wait_for_lock

    @property
    def values(self):
        return self.store.values

    @property
    def filings(self):
        return self.store.filings

    @property
    def company(self) -> str:
        return f"{self.profile.name} ({self.symbol})"

    def run(self) -> SymbolResult:
        try:
            return self._run()
        finally:
            self._prefetch.shutdown(wait=False, cancel_futures=True)
            try:
                # Released as soon as this company is done, not when the whole run finishes.
                self.control.call("release", symbol=self.symbol)
            except ControlError:
                pass  # the run's finish releases it anyway

    def _settle_first_list(self, state: dict, releases: list, spec, version: int, proposed: bool):
        """A first list (or one a check flagged before 2026-11-18) reads its newest four quarters first; lines none of
        them reports come off the list and go to its Left out (quality/list_checks.py), and the rest of its history is
        read with the lines that remain, in the same run. Nothing waits for the owner. Returns the releases, those
        processed, and the list."""
        first_list = proposed and not state.get("spec")
        flagged = bool((state.get("spec") or {}).get("checks"))
        ends = sorted({ref.period_end for ref in releases})[-list_checks.FIRST_QUARTERS:]
        if not (first_list or flagged) or self.reread or len({ref.period_end for ref in releases}) <= len(ends):
            return releases, self._process_releases(releases, spec, version), spec
        first = [ref for ref in releases if ref.period_end in ends]
        processed = self._process_releases(first, spec, version)
        unread = list_checks.unread_lines(spec, [
            self.store.unreported[ref.accession] if ref.accession in self.store.unreported
            else list_checks.noted_unreported((self.filings.get(ref.accession) or {}).get("notes")) for ref in first])
        if unread or flagged:
            self._leave_out([left_out.entry(group, kpi, list_checks.REASON_UNREAD, "rule")
                             for group in spec.groups for kpi in group.kpis if (group.key, kpi.key) in unread])
            groups = [{**group.model_dump(), "kpis": kpis} for group in spec.groups
                      if (kpis := [kpi.model_dump() for kpi in group.kpis if (group.key, kpi.key) not in unread])]
            spec = Spec.model_validate({"groups": groups, "names": spec.names})
            self._store_spec(spec, self.names, version, releases[-1].accession)
            self.result.lines_not_found = sorted(f"{group}.{kpi}" for group, kpi in unread)
            if unread:
                self.log(f"{self.symbol}: {len(unread)} lines no newest filing reports, moved to Left out: "
                         f"{', '.join(sorted(f'{g}.{k}' for g, k in unread))}")
        rest = [ref for ref in releases if ref not in first]
        return releases, processed + (self._process_releases(rest, spec, version) if spec.groups else []), spec

    def _run(self) -> SymbolResult:
        state = self.control.call("symbol_state", symbol=self.symbol)
        for _attempt in range(LOCK_WAITS if self.wait_for_lock else 0):
            if not state.get("locked"):
                break
            self.log(f"{self.symbol}: another run is working on this company; waiting")
            time.sleep(LOCK_WAIT_SECONDS)
            state = self.control.call("symbol_state", symbol=self.symbol)
        if state.get("locked"):
            # Another run is working on this company; two at once would pay twice and overwrite each other.
            self.result.skipped = True
            self.log(f"{self.symbol}: another run is working on this company; skipped")
            return self.result
        self._curations = {(row["group_key"], row["members_key"]): list(row["chosen"])
                           for row in state.get("curations") or []}
        self.store.load(state.get("values") or [], state.get("filings") or [], state.get("ownerRejected") or [])
        self._l5_start(state)  # off unless L5_PUBLISH_ENABLED: reads the log's slots once (steps/publish.py)
        self.learned_rules = {row["kind"]: row["status"] for row in state.get("learnedRules") or []}
        self.names = (state.get("spec") or {}).get("names") or {}
        self.previous_left_out = (state.get("spec") or {}).get("left_out") or []
        # Which filing gave each stored statement period: a quarter read from releases belongs to the newest release
        # that presents it.
        self._statement_owners = {
            (row["statement"], row["fiscal_year"], row["fiscal_period"], row["duration"]): row
            for row in state.get("statements") or []}
        # The registry's CIK opens the archive first, so the company comes from the filing list kept there.
        registered = state.get("cik")
        if registered:
            self.archive = Archive(self.control, self.symbol, int(registered), self.log)
            self.archive._listing()  # once, before the download threads start
        company = self.source.open_company(self.symbol, self.archive)
        self.profile = company.profile
        if self.archive is None or self.archive.cik != self.profile.cik:
            if self.archive is not None:
                self.log(f"{self.symbol}: the registry's CIK {self.archive.cik} is not SEC's {self.profile.cik}; "
                         "using SEC's")
            self.archive = Archive(self.control, self.symbol, self.profile.cik, self.log)
            self.archive._listing()
        self.archive.label(self.symbol, self.profile.name)
        self._archives = {self.profile.cik: self.archive}
        earlier = self._earlier_filers()
        known_urls = {filing["accession"]: filing["source_url"] for filing in self.filings.values() if filing.get("source_url")}
        # The window's reports, and the earlier 10-Qs of the first one's fiscal year: its year-ago columns reach that
        # year, whose Q4 needs all three of its quarters (domain/fiscal.py, with_first_year).
        listed = self.source.periodic_reports(company, self.reports_since - timedelta(days=300), known_urls, self.archive)
        listed = listed + _before_first(listed, [ref for filer, archive in earlier for ref in self.source.periodic_reports(
            filer, self.reports_since - timedelta(days=300), known_urls, archive)])
        reports = sorted(with_first_year(listed, self.reports_since, self.profile.fiscal_year_end), key=lambda ref: ref.filed)
        if is_owner_spec(state.get("spec")):
            return self._run_owner(state, company, earlier, known_urls, reports)
        # The stored list's reported periods and breakdowns bound every write from here, the reports' and the releases'
        # tables' too, which come before the list is settled (steps/kpi_list.py).
        self._list_bounds(state.get("spec"))
        pending = [ref for ref in reports if self.force or self._pending(ref)]
        for ref in reversed(reports):
            if ref not in pending and not self._archive_of(ref).has(_folder(ref), "xbrl.json"):
                # Read before the archive existed: stored now, once, without parsing it.
                self._archiving.append(self._prefetch.submit(self._archive_xbrl, ref))
        # The newest first (it gives the fiscal year's offset), then the rest a few ahead of the one being read: all at
        # once, a full re-read held every parsed report (about 2 GB a company; six companies took the runner down).
        for ref in pending[-1:] + pending[:_READ_AHEAD]:
            self._read_ahead(ref)
        # The earnings releases are listed while the reports are read: the listing waits only on SEC and the archive.
        passed: list[FilingRef] = []
        # From the window's first fiscal year's Q1, as the reports (domain/fiscal.py, with_first_year).
        listing = self._prefetch.submit(self._earnings_releases, company, earlier, self.since - timedelta(days=300), passed,
                                        known_urls)
        self.offset = self._year_offset(reports)
        for ref in reports:
            later = [other for other in pending if other.filed > ref.filed or (other.filed == ref.filed and other is not ref)]
            for other in later[:_READ_AHEAD]:
                self._read_ahead(other)
            reading = self._read_report(ref)
            if reading is not None:
                self.store.record_or_fail(reading)
        # The newest report's cover names the registrant: Quotiva's legal name for the company comes from it.
        if registrant := self._registrant(reports):
            self.store.name_registrant(*registrant)
        releases = [ref for ref in sorted(with_first_year(listing.result(), self.since, self.profile.fiscal_year_end),
                                          key=lambda ref: ref.filed) if self._is_earnings_document(ref)]
        for ref in passed:
            if ref.accession not in self.filings:
                self.store.record(FilingReading(ref, "skipped", notes=[_PASSED_OVER], counted=False))
        self._newest_release = max((ref.period_end for ref in releases if ref.period_end), default=None)
        if self.lists_only:
            # Only the list: Propose reads the latest quarter's documents beside the XBRL breakdowns just read.
            self._spec(state.get("spec"), releases)
            return self.result
        self._store_release_statements(reports, releases)
        if self._no_quarterly_reports(reports):
            self._write_extra(self._read_titled_pies(releases), "pie figures")
        for rows in self._read_chart_breakdowns(releases):
            self._write_extra(rows, "chart figures")
        self.store.write(self._bare_shares())
        self._write_extra(self._read_release_breakdowns(releases), "release breakdowns")
        for ref in releases:
            if self.force or self._pending(ref):
                for exhibit in ref.exhibits[:6]:
                    self._exhibit(exhibit)
        spec, version, proposed = self._spec(state.get("spec"), releases)
        self._owner_edited = bool((state.get("spec") or {}).get("owner_edited_at"))
        if spec is not None:
            self._apply_windows(spec)
        if spec is not None and not proposed:
            self._carry_owner_additions(spec, version, state.get("previousSpec"), releases)
        if spec is not None:
            releases, processed, spec = self._settle_first_list(state, releases, spec, version, proposed)
            latest_end = releases[-1].period_end if releases else None
            # An evaluation on stored lists scores the readers, so it keeps the list as stored (no audit call).
            audit = os.environ.get("KPI_EVAL_LISTS") != "stored" and not self.reread
            if audit and not proposed and any(ref.period_end == latest_end for ref in processed):
                previous_spec = spec
                updated = self._maintain(spec, version, [ref for ref in releases if ref.period_end == latest_end])
                if updated is not None:
                    spec, version = updated
                    if only_adds(previous_spec, spec):
                        # New KPIs are looked for in the last four quarters; older filings keep their readings and
                        # simply move to the new list version (a full re-read took TSMC 38 of 63 minutes).
                        cutoff = latest_end - timedelta(days=370)
                        for ref in releases:
                            if ref.period_end < cutoff:
                                self._carry_to_version(ref, version)
                        self._process_releases([ref for ref in releases if ref.period_end >= cutoff], spec, version)
                    else:
                        self._process_releases(releases, spec, version)
        prospectus = self._prospectus(company, reports)
        # Each breakdown's year before its first report, from that report's comparatives (a recent listing; Brookfield
        # Asset Management, filing 10-Qs since 2025).
        self.store.write(self._year_ago_quarters())
        self.store.write(self._retire_named_remainders())
        if prospectus is not None:
            self._store_prospectus_breakdowns(prospectus)
            if spec is not None:
                self._read_prospectus_quarters(prospectus, releases, spec, version)
            # After the prospectus, whose audited figures stand where both give a quarter.
            self.store.write(self._fill_release_columns(releases))
        if spec is not None:
            self.store.write(self._adopt_listed_keys(spec))
            self.store.write(self._fill_tagged_metrics(reports, spec))
            self.store.write(self._fill_quarter_tables(releases))
            self.store.write(self._fill_quoted_rows(releases))
        # Across periods, in this order: each step sees what the one before wrote, in memory; what changed is sent once.
        # The steps build on each other, so they store all of their results or none: a step failing part way (the run
        # fails) sends nothing, never re-keyed quarters without the Q4 derived from them.
        self.store.hold()
        try:
            self._cross_period(releases, spec)
        except BaseException:
            self.store.discard()
            raise
        self.store.release()
        self._l5_cell_records()  # off unless L5_PUBLISH_ENABLED: evidence for this run's cell and quote readings
        # Off unless L5 is on; never in production.
        self._publish_l5(self._l5_nine_months(self._l5_derived, reports) + self._l5_chart_derived(),
                         written=self._l5_written())
        self.result.q4_gaps = self._q4_gaps()
        self.result.served_changes = self.store.served_changes()
        if self.result.served_changes:
            self.log(f"{self.symbol}: served figures changed: {self.result.served_changes}")
        live = [v for v in self.values.values() if v["method"] == "ai" and v["validation_status"] != "rejected"]
        self.result.release_values = len(live)
        self.result.release_verified = sum(1 for v in live if v["validation_status"] == "verified")
        if len(live) >= 5 and self.result.release_verified < 0.5 * len(live):
            self.log(f"{self.symbol}: only {self.result.release_verified} of {len(live)} release values are verified")
        if self.result.q4_gaps:
            self.log(f"{self.symbol}: no Q4 for {', '.join(self.result.q4_gaps[:10])}")
        for future in self._archiving:
            future.exception()  # archiving finishes before the download threads are shut down
        self.log(f"{self.symbol}: filing archive {self.archive.reads} read ({self.archive.submissions} full submissions "
                 f"and {self.archive.lists} filing list instead of SEC), {self.archive.writes} added")
        self.registry_reports = self._registry_stage(reports, releases)  # off unless the V2 development path is on; never in production
        return self.result

    def _run_owner(self, state: dict, company, earlier: list, known_urls: dict, reports: list[FilingRef]) -> SymbolResult:
        """An owner-built company: a new filing fills only its new period into the owner's lines, by code from each line's
        stored source (owner/refresh.py). No KPI list, no AI, no re-read: no other step of the run touches it."""
        self.control = self.store.control = NoAi(self.control)
        self.result.owner_locked = True
        for ref in reports:
            # A report's period is known before its XBRL is read: the filing's own period of report.
            if ref.period_end is None and (reported := getattr(ref.filing, "period_of_report", None)):
                ref.period_end = date.fromisoformat(str(reported)[:10])
        # A foreign filer's interim 6-K reports, then its results 6-Ks, both told apart by code (owner/foreign.py); any
        # other furnished filing would take the AI, so only 8-K Item 2.02 releases besides.
        reports = sorted(reports + self.source.interim_reports(company, self.reports_since - timedelta(days=300),
                                                               known_urls, self.archive), key=lambda ref: ref.filed)
        passed: list[FilingRef] = []
        listed = self._earnings_releases(company, earlier, self.since - timedelta(days=300), passed, known_urls)
        # Interim reports without XBRL (Nebius's operating and financial review): their quarter's report, not a release.
        reports = sorted(reports + interim_reviews(listed, reports, self._owner_texts), key=lambda ref: ref.filed)
        releases = sorted([ref for ref in listed if ref.confirmed] + results_releases(
            listed, reports, self._owner_facts, self._owner_text), key=lambda ref: ref.filed)
        rejected = {(row["group_key"], row["kpi_key"], row["fiscal_year"], row["fiscal_period"])
                    for row in state.get("ownerRejected") or []}
        owner_registry, self._owner_registry_context = self._owner_registry_resolution(
            state["spec"], state.get("values") or [], reports=reports, releases=releases)
        refresh = OwnerRefresh(self.symbol, state["spec"], state.get("values") or [], self.filings, rejected=rejected,
                               facts=self._owner_facts, document=self._owner_document,
                               capture=self._owner_captured if self._l5_company else None,
                               mappings=self._l5_book.mappings_of(self._l5_book.company_id) if self._l5_book else None,
                               registry=owner_registry)
        fresh = [ref for ref in reports if ref.period_end and refresh._pending(ref)]
        plan = refresh.plan(reports, releases)
        self._owner_recasts(company, refresh, plan)
        for line in plan.log:
            self.log(line)
        self.store.write(plan.rows)
        self.evidenced = [EvidencedReading(row, (evidence,), documents=(source.payload(),) if source else (),
                                           path=path_of(row, True)) for row, evidence, source in refresh.evidenced(plan)]
        if plan.retire:  # only after the reprint is stored: the control plane refuses a retirement without it
            self.store.retire(plan.retire)
            self.log(f"{self.symbol}: {len(plan.retire)} replaced figures retired by their reprint")
        self.store.file([FilingReading(outcome.ref, outcome.status, period_end=outcome.period_end,
                                       fiscal_year=outcome.fiscal_year, fiscal_period=outcome.fiscal_period,
                                       spec_version=state["spec"].get("version"), notes=outcome.notes)
                         for outcome in plan.filings], Counter(row["source_accession"] for row in plan.rows))
        self.store.hand_reads([entry.record() for entry in plan.hand])
        self.result.hand_reads = len(plan.hand)
        # Every recent 6-K looked at is recorded, as the AI path does: one with no exhibit or outside the earnings weeks as
        # passed over, one the code found to be no results or report as NOT_RESULTS. Unrecorded, Review counted each
        # unread for 30 days (STM's and HSBC's share buyback notices, 2026-12-01).
        used = {ref.accession for ref in [*reports, *releases]} | {outcome.ref.accession for outcome in plan.filings}
        for ref in passed:
            if ref.accession not in self.filings and ref.accession not in used:
                self.store.record(FilingReading(ref, "skipped", notes=[_PASSED_OVER], counted=False))
        recent = self._today - timedelta(days=35)
        for ref in listed:
            stored = self.filings.get(ref.accession)
            if (ref.form.upper() == "6-K" and not ref.confirmed and ref.accession not in used and ref.filed >= recent
                    and stored is None):
                self.store.record(FilingReading(ref, "skipped", notes=[NOT_RESULTS], counted=False))
        # The finder: what the new reports give beyond the owner tables, for the owner to check. It writes no figure.
        findings = run_findings(GapFinder(self.symbol, state["spec"], state.get("values") or []), reports, fresh,
                                refresh._facts_of)
        self.store.gap_findings([finding.record() for finding in findings])
        self._publish_l5(owner_derived([row for row in plan.rows if row["method"] == "derived"],  # off unless L5 is on
                                       refresh.derived_inputs(plan)), owner=True, written=plan.rows)
        self.result.gap_findings = len(findings)
        self.result.needs_review = sum(1 for row in plan.rows if row["validation_status"] == "needs_review")
        self.result.served_changes = self.store.served_changes()
        self.registry_reports = self._registry_stage(reports, releases, no_ai=True)  # off unless the V2 development path is on; never in production
        return self.result

    def _owner_recasts(self, company, refresh: OwnerRefresh, plan) -> None:
        """8-Ks of the last RECAST_LOOKBACK that recast reported history, each looked at once: the owner checks the
        tables they name (owner/disclosures.py). A listing that fails is left for the next run."""
        listing = getattr(self.source, "recast_disclosures", None)
        if listing is None:
            return
        try:
            found = [ref for ref in listing(company, self._today - RECAST_LOOKBACK, self.archive)
                     if ref.accession not in self.filings]
            texts = [(ref, " ".join(self.source.exhibit_html(e) or "" for e in ref.exhibits)) for ref in found]
        except Exception as error:  # noqa: BLE001 - the owner's tables are refreshed all the same
            self.log(f"{self.symbol}: recast 8-Ks not looked at ({type(error).__name__}: {error})"[:300])
            return
        hand, outcomes = recast_checks(refresh, texts)
        plan.hand += hand
        plan.filings += outcomes
        plan.log += [f"{self.symbol}: {o.ref.form} {o.ref.accession} recasts reported history; {o.notes[-1]}" for o in outcomes]

    def _cross_period(self, releases, spec) -> None:
        """The steps across periods, while the store holds their writes in memory."""
        self.store.write(self._unfile_quarters())
        self.store.write(self._refile_annuals())
        self.store.write(self._withdraw_unproven_clears())
        self.store.write(self._recheck_flagged())
        self.store.write(self._stand_stated_figures())
        self.store.write(self._link_replays())
        self.store.write(self._release_held_breakdowns())
        self.store.write(self._anchor_ai_breakdowns())
        self.store.write(self._prove_flagged(releases, list_parents(spec)))
        self.store.write(self._release_held_breakdowns())
        self.store.write(self._stand_tied_rows())
        self.store.write(self._join_custom_axes())
        self.store.write(self._merge_own_report_duplicates())
        self.store.write(self._unify_series())
        self.store.write(self._join_year_remainders())
        if held := lines_outside_segment_eras(self.values):
            self.log(f"{self.symbol}: {len(held)} figures held: they name a segment the company did not report then")
            self.store.write(held)
        self.store.write(self._unify_release_series(releases))
        self.store.write(self._adopt_restated_quarters())
        for rows in self._fix_mislabelled_quarters():
            self.store.write(rows)
        if held := unbalanced_quarters(self.values, METRIC_TOTAL):
            self.log(f"{self.symbol}: {len(held)} figures held: their group's lines do not add up to its total")
            self.store.write(held)
        self._l5_derived = self._derive(spec)
        self.store.write(self._l5_derived)
        self.store.write(self._harmonize_labels())
        self.store.write(self.store.reread_disagreements())
        if self.result.rule_evidence:
            self.log(f"{self.symbol}: learned rules now {self.store.rule_evidence(self.result.rule_evidence)}")

    def _write_extra(self, rows: list[dict], what: str) -> None:
        """Figures a filing's report will replace or that only add to it: failing to store them never holds up the KPIs."""
        try:
            self.store.write(rows)
        except Exception as error:  # noqa: BLE001
            self.log(f"{self.symbol}: {what} not stored ({type(error).__name__}: {error})"[:300])

    def _earlier_filers(self) -> list:
        """The filers the company's stored filings came from besides its current one: a reorganization gives the company a
        new filer (ExxonMobil Holdings took Exxon Mobil Corp's ticker in 2026), and its history stays with the old. Each
        is listed with its own archive, so its filings are still re-read; one that cannot be opened is left out."""
        ciks = sorted({int(match.group(1)) for filing in self.filings.values()
                       if (match := _FILER.search(filing.get("source_url") or ""))} - {self.profile.cik})
        filers = []
        for cik in ciks:
            archive = Archive(self.control, self.symbol, cik, self.log)
            archive._listing()  # once, before the download threads start
            try:
                filers.append((self.source.open_filer(cik, self.profile, archive), archive))
            except Exception as error:  # noqa: BLE001 - the current filer is read without it
                self.log(f"{self.symbol}: earlier filer {cik} not listed ({type(error).__name__}: {str(error)[:200]})")
                continue
            self._archives[cik] = archive
            self.log(f"{self.symbol}: earlier filer {cik} listed with the current one ({self.profile.cik})")
        return filers

    def _earnings_releases(self, company, earlier: list, since: date, passed: list, known_urls: dict) -> list[FilingRef]:
        """The current filer's releases, then each earlier filer's from before the current one's first."""
        listed = self.source.earnings_releases(company, since, self.archive, passed, known_urls)
        return listed + _before_first(listed, [ref for filer, archive in earlier
                                               for ref in self.source.earnings_releases(filer, since, archive, None, known_urls)])

    def _archive_of(self, ref: FilingRef) -> Archive:
        """The archive of the filer that filed it (an earlier filer's filings sit under its own ID)."""
        cik = getattr(ref.filing, "cik", None)
        return self._archives.get(int(cik), self.archive) if cik else self.archive

    def _store_prospectus_breakdowns(self, ref: FilingRef) -> None:
        reading, renamed = self._read_prospectus_breakdowns(ref)
        if reading is None:
            return
        try:
            self.store.record(reading)
            self.store.write(self._join_prospectus_names(renamed))
        except Exception as error:  # noqa: BLE001 - the history is extra
            self.log(f"{self.symbol}: prospectus breakdowns not stored ({type(error).__name__}: {error})"[:300])


_FILER = re.compile(r"/edgar/data/(\d+)/")


def _before_first(current: list[FilingRef], earlier: list[FilingRef]) -> list[FilingRef]:
    """An earlier filer's filings from before the current filer's first: after it, the old filer files only for itself
    (a subsidiary's debt reports), not as the company. Never one the current filer lists too."""
    first = min((ref.filed for ref in current), default=None)
    listed = {ref.accession for ref in current}
    return [ref for ref in earlier if ref.accession not in listed and (first is None or ref.filed < first)]
