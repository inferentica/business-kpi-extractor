"""One company's stored figures and filings, and the one way to change them. Steps read them here, read-only, and hand
back the rows they want written: nothing else writes values or filings to the control plane."""
from __future__ import annotations

from decimal import Decimal

from dataclasses import dataclass, field
from datetime import date
from types import MappingProxyType

from .ai import KpiSpec
from .quality.checks import parts_over_total
from .quality.reasons import REREAD_NOTE, SCALE_BY_ROUNDING, has, without
from .quality.stated import stated_in_filing
from .sources import accepts_url
from .sources.base import FilingRef
from .steps.shared import AI_GROUP_PREFIX, CHART_METHOD, value_key

# The most attempts the store accepts for a filing: a count past it would fail the company's whole store.
_STORED_ATTEMPTS = 100
# Rows sent in one call.
_BATCH = 400


def _source_document(value) -> bool:
    """A value points to one of its source's own documents (SEC EDGAR's today), or to none."""
    return accepts_url(value.get("source_url"))


def chart_share(value) -> bool:
    """A slide's share standing in for an amount its quarter's report gives later (TSMC's technology pie)."""
    return value.get("method") == CHART_METHOD and value.get("unit") == "percent" and "share_of" in (value.get("locator") or {})


def _keeps_verified(existing, incoming) -> bool:
    # A figure read from a slide's chart is kept too against the same filing's unchecked reading of its text. A chart's
    # share never is: it only stands in for the amount, which takes its place served or held (TSMC's Q3 2026 nodes,
    # whose report was held whole on 2026-11-13 and kept out by the slide's percentages).
    if chart_share(existing) and not chart_share(incoming):
        return False
    return (existing["validation_status"] == "verified" and incoming["validation_status"] == "needs_review"
            and (existing.get("source_accession") != incoming.get("source_accession") or existing.get("method") == CHART_METHOD))


@dataclass
class FilingReading:
    """What came of reading one filing: its rows and how it ended."""
    ref: FilingRef
    status: str
    records: list[dict] = field(default_factory=list)
    period_end: date | None = None
    fiscal_year: str | None = None
    fiscal_period: str | None = None
    spec_version: int | None = None
    notes: list[str] = field(default_factory=list)
    counted: bool = True
    error: Exception | None = None
    # What a periodic report's figures are reported in (xbrl/report_standard.py); an earnings release takes its report's.
    accounting_standard: str | None = None
    currency: str | None = None
    # The listed lines a reading found no line for, in full (its "not reported" note is cut at 300 characters).
    unreported: list[str] | None = None


def failed_reading(ref: FilingRef, error: Exception, spec_version: int | None = None) -> FilingReading:
    return FilingReading(ref, "failed", spec_version=spec_version, notes=[f"{type(error).__name__}: {error}"[:300]], error=error)


class CompanyStore:
    def __init__(self, control, symbol: str, result, log=print, language: str = "en"):
        self.control = control
        self.symbol = symbol
        self.language = language  # the source's filing language: labels are kept as reported, in it
        self.result = result
        self.log = log
        self._values: dict[tuple, MappingProxyType] = {}
        self._filings: dict[str, dict] = {}
        self.unreported: dict[str, frozenset[str]] = {}  # this run's readings: accession → lines it found no line for
        self.owner_rejected: list[dict] = []
        # Each listed KPI's reported periods (group key, KPI key) -> (since, until): a figure outside them is not kept.
        self.windows: dict[tuple[str, str], tuple[str | None, str | None]] = {}
        # Each listed breakdown (group key) -> (its total line's key, {(group key, KPI key): parent}): a new figure whose
        # period's served lines then overshoot their total is held (`_hold_overlaps`).
        self.breakdowns: dict[str, tuple[str | None, dict[tuple[str, str], str]]] = {}
        self._loaded: dict[tuple, MappingProxyType] = {}
        # What the control plane holds for each row, as last loaded or sent; and, while held, the rows written since.
        self._remote: dict[tuple, MappingProxyType] = {}
        self._holding = False
        self._touched: set[tuple] = set()
        self._before: dict[tuple, MappingProxyType] = {}
        self._owner_rejected: set[tuple] = set()
        self.values = MappingProxyType(self._values)
        self.filings = MappingProxyType(self._filings)

    def load(self, values: list[dict] = (), filings: list[dict] = (), owner_rejected: list[dict] = ()) -> None:
        """What the control plane holds for the company, in place of anything held before. It does not send rejected rows;
        `owner_rejected` names those the owner rejected, which no reading may bring back."""
        self.owner_rejected = list(owner_rejected)
        self._owner_rejected = {value_key(row) for row in owner_rejected}
        self._values.clear()
        self._values.update({value_key(value): MappingProxyType(dict(value)) for value in values})
        self._loaded = dict(self._values)
        self._remote = dict(self._values)
        self._filings.clear()
        self._filings.update({filing["accession"]: filing for filing in filings})

    def write(self, rows: list) -> None:
        for start in range(0, len(rows), _BATCH):
            self._send(values=rows[start:start + _BATCH])

    def hold(self) -> None:
        """From here, written rows change the company's figures in memory only, until release(). Steps that each settle
        a part of the figures (one flags a breakdown, a later one stands it back) were each a stored change: every run
        left dated versions that lasted seconds (KKR 835 in a day). Readings recorded per filing are never held."""
        self._holding, self._touched, self._before = True, set(), dict(self._values)

    def discard(self) -> None:
        """Drops every row written since hold(), sending nothing: the figures are as they were before it. Steps that
        build on each other (quarters re-keyed or restated, then Q4 derived from them) store all of their results or
        none, so a step failing part way never leaves an old derived Q4 served on inputs since changed."""
        self._holding, self._touched = False, set()
        self._values.clear()
        self._values.update(self._before)

    def release(self) -> None:
        """Sends each held row whose final state differs from what the control plane holds, once."""
        self._holding = False
        rows = [dict(self._values[key]) for key in sorted(self._touched)
                if key in self._values and _changed(self._values[key], self._remote.get(key))]
        self._touched = set()
        for start in range(0, len(rows), _BATCH):
            self.control.call("store", symbol=self.symbol, filings=[], values=rows[start:start + _BATCH])
        self._remote.update({value_key(row): MappingProxyType(row) for row in rows})
        self.result.values += len(rows)

    def record(self, reading: FilingReading, unread_groups: set[str] | None = None) -> None:
        """A filing and its rows, in one call. A re-read replaces the filing's earlier reading: values it no longer
        produces (a KPI key the new list renamed, a figure now read differently, rows an older extractor kept) stop being
        served. Only a reading that finished replaces the last one: a failed or empty attempt keeps the good values it had."""
        ref, records = reading.ref, reading.records
        if reading.error is not None:
            self.result.errors.append(f"{ref.accession}: {reading.notes[0]}")
        previous = self._filings.get(ref.accession)
        method = "ai" if ref.role == "earnings_release" else "xbrl"
        if reading.status in ("processed", "needs_review"):
            earlier = [value for value in self._values.values()
                       if value["method"] == method and value.get("source_accession") == ref.accession
                       and value["validation_status"] != "rejected"]
            records = _keep_groups(records, earlier)
            fresh = {value_key(record) for record in records}
            had = {value_key(value) for value in earlier}
            # Figures the new reading put under keys the earlier one did not have: a renamed line takes its old line's place.
            read_again = {(record["fiscal_year"], record["fiscal_period"], _rounded(record["value"])) for record in records
                          if value_key(record) not in had}
            records = records + [
                {**value, "validation_status": "rejected", "notes": ["replaced by a newer reading of this filing"]}
                for value in earlier
                if value_key(value) not in fresh and not self._still_stated(value, read_again)
                # A group not read this run keeps its rows (flagged, and so not served): they are why it is not read.
                and value["group_key"].removeprefix(AI_GROUP_PREFIX) not in (unread_groups or set())
            ]
            # A figure the filing gives rounded where the stored one is exact (Adobe's Q4 FY2025 customer group: the
            # release's "$1.72 billion" beside 1,718 from the 10-K's year less its quarters) keeps the exact one: written
            # here and refined again later in the run, each run left 1,718 → 1,720 → 1,718 in its history.
            # (A figure fitted to its series' scale is left to reread_disagreements, which takes the filing's scale.)
            kept = {value_key(value): value for value in earlier
                    if value["validation_status"] == "verified" and not has(value.get("notes"), "rescaled")}
            records = [record for record in records if not (
                (stored := kept.get(value_key(record))) and record["validation_status"] != "rejected"
                and rounding_of(record["value"], stored["value"]))]
        records = cell_copies(records, self.windows)
        filing = self._filing_record(reading, sum(1 for record in records if record["validation_status"] != "rejected"))
        self._send(filings=[filing], values=records)
        self._filings[ref.accession] = filing
        if reading.unreported is not None:
            self.unreported[ref.accession] = frozenset(reading.unreported)
        if not reading.counted:
            return
        self.result.filings += 1
        self.result.needs_review += sum(1 for record in records if record["validation_status"] == "needs_review")
        self.log(f"{self.symbol}: {ref.form} {ref.filed} {reading.status} ({filing['value_count']} values)")

    def _filing_record(self, reading: FilingReading, value_count: int) -> dict:
        ref, previous = reading.ref, self._filings.get(reading.ref.accession)
        return {
            "accession": ref.accession, "form": ref.form, "filed_at": ref.filed.isoformat(), "document_role": ref.role,
            "period_end": reading.period_end.isoformat() if reading.period_end else None, "fiscal_year": reading.fiscal_year,
            "fiscal_period": reading.fiscal_period, "status": reading.status, "spec_version": reading.spec_version,
            "value_count": value_count, "attempts": min(_STORED_ATTEMPTS, previous.get("attempts", 0) + 1) if previous else 1,
            "notes": [note[:300] for note in reading.notes][:30], "source_url": ref.source_url,
            "accounting_standard": reading.accounting_standard, "currency": reading.currency, "language": self.language,
        }

    def file(self, readings: list[FilingReading], value_counts: dict[str, int] | None = None) -> None:
        """Filings recorded as read whose rows went out through write() (an owner-built company's, owner/refresh.py). Unlike
        record(), nothing the filing gave before is withdrawn: an owner-built period is never changed by a reading."""
        filings = [self._filing_record(reading, (value_counts or {}).get(reading.ref.accession, 0)) for reading in readings]
        for start in range(0, len(filings), 40):
            self._send(filings=filings[start:start + 40])
        for filing in filings:
            self._filings[filing["accession"]] = filing
        self.result.filings += len(filings)

    def hand_reads(self, entries: list[dict]) -> None:
        """The owner's "new quarter to read by hand" queue (business_kpi_hand_reads): lines no code reader could place."""
        for start in range(0, len(entries), 200):
            self.control.call("store", symbol=self.symbol, filings=[], values=[], handReads=entries[start:start + 200])

    def retire(self, items: list[dict]) -> None:
        """Old lines' figures a stored reprint replaces (owner/replaced.py), sent after the reprint's rows: the control plane
        owner-rejects each with its note and removes the new lines' stale marks (public.kpi_retire_replaced)."""
        for start in range(0, len(items), 200):
            self.control.call("store", symbol=self.symbol, filings=[], values=[], retire=items[start:start + 200])

    def gap_findings(self, entries: list[dict]) -> None:
        """What an owner-built company's new reports give beyond its owner tables (owner/finder.py), for the owner to
        check: kept apart in business_kpi_gap_findings, never in the figures or Review."""
        for start in range(0, len(entries), 200):
            self.control.call("store", symbol=self.symbol, filings=[], values=[], gapFindings=entries[start:start + 200])

    def _still_stated(self, value, read_again: set[tuple]) -> bool:
        """A verified figure the new reading of its filing did not produce, kept: its filing states it where it was read,
        the new reading put that figure under no other key, and its KPI is still listed. A later reading missing a figure
        is no evidence against it (KKR's Q4 2019 capital invested, $9.8B, dropped by a re-read on 2026-11-09)."""
        if value["validation_status"] != "verified" or value.get("method") != "ai":
            return False
        if (value["fiscal_year"], value["fiscal_period"], _rounded(value["value"])) in read_again:
            return False  # read again under another key or group: that reading takes its place
        if self.windows and (value["group_key"], value["kpi_key"]) not in self.windows:
            return False  # its KPI left the list
        return stated_in_filing(value.get("unit") or "", float(value["value"]), value.get("locator"), value.get("notes"),
                                value.get("kpi_label"))

    def record_or_fail(self, reading: FilingReading, unread_groups: set[str] | None = None) -> None:
        """As record; a reading that cannot be stored marks its filing failed, so one bad filing does not stop the company."""
        try:
            self.record(reading, unread_groups)
        except Exception as error:  # noqa: BLE001
            if reading.error is not None:
                raise
            self.record(failed_reading(reading.ref, error, reading.spec_version), unread_groups)

    def served_changes(self) -> dict:
        """What this run changed among the figures served: every run says so, so a change that should have changed
        nothing (a refactor, a new reader) shows itself without anyone comparing tables."""
        served = lambda rows: {key: row for key, row in rows.items() if row["validation_status"] == "verified"}  # noqa: E731
        before, after = served(self._loaded), served(self._values)
        added = [key for key in after if key not in before]
        removed = [key for key in before if key not in after]
        changed = [key for key in after if key in before and float(after[key]["value"]) != float(before[key]["value"])]
        renamed = [key for key in after if key in before and (after[key].get("kpi_label"), after[key].get("group_label"))
                   != (before[key].get("kpi_label"), before[key].get("group_label"))]
        if not (added or removed or changed or renamed):
            return {}
        return {"added": len(added), "removed": len(removed), "changed": len(changed), "renamed": len(renamed),
                "examples": [{"change": kind, "group": key[0], "kpi": key[1], "year": key[2], "period": key[3]}
                             for kind, keys in (("changed", changed), ("removed", removed), ("added", added), ("renamed", renamed))
                             for key in keys[:5]][:10]}

    def reread_disagreements(self) -> list[dict]:
        """Verified figures that a new reading of their own filing now gives differently, held for the owner with the
        figure served before in a note. The retrace of 2026-11-09 re-read 790 filings: it fixed old misreadings and made
        new ones (Salesforce's cRPO read as its total RPO, JPMorgan's client lines one row down) alike, and no check tells
        the two apart. The same filing read two ways is a question, not an answer."""
        rows = []
        for key, before in self._loaded.items():
            now = self._values.get(key)
            if (now is None or before["validation_status"] != "verified" or now["validation_status"] != "verified"
                    or before.get("owner_decision") or now.get("source_accession") != before.get("source_accession")):
                continue
            if rounding_of(now["value"], before["value"]):
                # The same figure rounded (the release's headline for its table's cell: KKR's uncalled commitments,
                # 107,592 then 108,000 million): the exact one is kept. Its scale, once fitted to its series, is now the
                # filing's: Visa's 39,213 under "Processed Transactions (millions)" is the text's "39.2 billion".
                kept = dict(before)
                if has(kept.get("notes"), "rescaled") and (said := (now.get("locator") or {}).get("value_text")):
                    kept["notes"] = [*without(kept["notes"], "rescaled"), f"{SCALE_BY_ROUNDING} {said}"]
                rows.append(kept)
            elif not rounding_of(before["value"], now["value"]) and _differs(now["value"], before["value"]):
                rows.append({**now, "validation_status": "needs_review",
                             "notes": [*(now.get("notes") or []), f"{REREAD_NOTE} {_figure(before['value'])}"]})
        return rows

    def carry(self, carried: dict) -> None:
        """A finished filing moved to a new KPI list version, its readings kept."""
        self._send(filings=[carried])
        self._filings[carried["accession"]] = {**self._filings[carried["accession"]], "spec_version": carried["spec_version"]}

    def name_registrant(self, ref, name: str) -> None:
        """The registrant's name on a report's cover, kept with the filing as it is stored: Quotiva takes the company's
        legal name from its newest report's (owner, 2026-11-13). Sent only when new or changed, as a whole filing record:
        a report read in an earlier run is held as the control plane lists it, without its form, date or role, and the
        store refuses a filing without them (every company's second run failed on it)."""
        previous = self._filings.get(ref.accession)
        if previous is None or previous.get("registrant_name") == name:
            return
        filing = {**previous, "accession": ref.accession, "form": ref.form, "filed_at": ref.filed.isoformat(),
                  "document_role": ref.role, "registrant_name": name}
        self._send(filings=[filing])
        self._filings[ref.accession] = filing

    def statements(self, accession: str, lines: list[dict]) -> None:
        self.control.call("store_statements", symbol=self.symbol, accession=accession, lines=lines)

    def spec(self, payload: dict) -> None:
        self.control.call("store", symbol=self.symbol, spec=payload)

    def rule_evidence(self, rows: list[dict]) -> list:
        """Learned rules' evidence from this company, and each rule's state after it (the service moves states)."""
        states: list = []
        for start in range(0, len(rows), 500):
            reply = self.control.call("store", symbol=self.symbol, filings=[], values=[], ruleEvidence=rows[start:start + 500])
            states = (reply or {}).get("rules") or states
        return states

    def curation(self, group_key: str, members_key: str, chosen: list[str]) -> None:
        self.control.call("store", symbol=self.symbol, filings=[], values=[], curations=[
            {"group_key": group_key, "members_key": members_key, "chosen": chosen}])

    def _in_window(self, value: dict) -> bool:
        """A figure for a period its KPI is reported for, or one set aside (the reason it is written at all)."""
        window = self.windows.get((value.get("group_key"), value.get("kpi_key")))
        if not window or value.get("validation_status") == "rejected" or not value.get("period_end"):
            return True
        since, until = window
        return KpiSpec.model_construct(since=since, until=until).reported_at(value["period_end"])

    def _hold_overlaps(self, values: list[dict]) -> list[dict]:
        """New breakdown figures that would be served beside lines of another basis are held, whichever step wrote them
        (a release's reading, a year-ago column, a learned table layout, a list audit's new key): the period's served lines
        with them would overshoot the total they were read against (quality/checks.py `parts_over_total`). Adobe's Q4
        FY2026 release printed its customer groups on the old basis and on the next year's; the five lines stored together
        made the table twice its total (2026-12-10). Figures already served and the owner's are left as they are."""
        def period(v):
            return (v.get("group_key"), v.get("fiscal_year"), v.get("fiscal_period"))
        new = {value_key(v): v for v in values if v.get("validation_status") == "verified" and v.get("value") is not None
               and v.get("group_kind") == "revenue_breakdown" and v.get("group_key") in self.breakdowns
               and not v.get("owner_decision") and not (self._values.get(value_key(v)) or {}).get("owner_decision")}
        touched = {period(v) for v in new.values()}
        if not touched:
            return values
        rows: dict[tuple, dict] = {}
        for v in [*self._values.values(), *values]:
            if period(v) in touched:
                rows.setdefault(period(v), {})[value_key(v)] = v
        held: dict[tuple, dict] = {}
        for key, by_key in rows.items():
            served = [v for v in by_key.values() if v.get("validation_status") == "verified" and v.get("value") is not None]
            total_key, parents = self.breakdowns[key[0]]
            mine = [v for v in served if value_key(v) in new]
            totals = {float(t) for v in mine if isinstance(t := (v.get("locator") or {}).get("total"), (int, float)) and t}
            totals = totals or {float(v["value"]) for v in served if v.get("kpi_key") == total_key}
            for total in sorted(totals):
                # The lines read against this total (or against none): a line's stored total can be its parent's, a
                # subtotal (JPMorgan's noninterest revenue lines), whose lines are not this total's parts.
                under = [v for v in served if not isinstance(t := (v.get("locator") or {}).get("total"), (int, float))
                         or abs(t - total) <= 0.01 * abs(total)]
                if (error := parts_over_total(under, total, parents, total_key)) is not None:
                    note = f"parts differ from the total by {error:.1%}"
                    held.update({value_key(v): {**v, "validation_status": "needs_review",
                                                "notes": [*(v.get("notes") or []), note]} for v in mine})
                    break
        if held:
            self.log(f"{self.symbol}: {len(held)} new breakdown figures held: with the lines already served their "
                     "period overshoots its total")
        return [held.get(value_key(v), v) for v in values]

    def _send(self, *, filings: list[dict] | None = None, values: list | None = None) -> None:
        # Stored rows are read-only, so a step may hand one back as it is: it goes out as a plain record.
        values = list({value_key(value): dict(value) for value in values or []}.values())  # one row per key per write
        values = self._hold_overlaps(values)
        # The owner's mark is the control plane's to keep: it clears it itself when a row may change.
        values = [{key: item for key, item in value.items() if key != "owner_decision"} for value in values]
        # A note once: a check that settles a part each run, which the whole breakdown then holds back, added its note
        # again every run until JPM's reached the control plane's 40 and its run failed.
        values = [{**value, "notes": list(dict.fromkeys(value["notes"]))} if value.get("notes") else value for value in values]
        # A figure from outside SEC filings (Unity's segment spreadsheet on its investor site) was entered by the owner:
        # the extractor never rewrites it, and the control plane takes only SEC sources, so carrying one in a write
        # failed the whole run. A figure worked out from one keeps it out of its source.
        values = [value if _source_document(value) else {**value, "source_url": None}
                  for value in values if _source_document(value) or value.get("method") == "derived"]
        outside = [value for value in values if not self._in_window(value)]
        if outside:
            self.log(f"{self.symbol}: {len(outside)} readings outside their KPI's reported periods not kept")
            values = [value for value in values if self._in_window(value)]
        if not values and not filings:
            return
        if self._holding and not filings:
            self._apply(values)
            self._touched.update(value_key(value) for value in values)
            return
        self.control.call("store", symbol=self.symbol, filings=filings or [], values=values)
        self._apply(values)
        self._remote.update({value_key(value): self._values[value_key(value)] for value in values
                             if value_key(value) in self._values})
        self.result.values += len(values)

    def _apply(self, values: list[dict]) -> None:
        """The rows as the control plane keeps them, in memory."""
        for value in values:
            existing = self._values.get(value_key(value))
            if existing and _keeps_verified(existing, value):
                continue  # as store_business_kpis does: another filing's unchecked reading never replaces a verified one
            # As it does for what the owner decided. A re-read of a report once withdrew SpaceX's confirmed Q2 2025 here but
            # not there, so its year-ago quarter looked empty and came back beside them under the segment's old name.
            if (existing and existing.get("owner_decision")) or value_key(value) in self._owner_rejected:
                continue
            self._values[value_key(value)] = MappingProxyType(value)




def _rounded(value) -> float:
    return round(float(value), 6)


def _keep_groups(records: list[dict], earlier: list[dict]) -> list[dict]:
    """A breakdown read again keeps the group its earlier reading of the filing used. The KPI list may name a breakdown
    anew (Apple's products became kpi_revenue_by_product_type), and a re-read under the new name moved its lines out of
    their series. A group new to the filing's readings takes an earlier one when the earlier one is not in the new
    reading, its lines share their keys, and every shared line reads the same figure. Groups both readings have stay."""
    read_now = {record["group_key"] for record in records}
    new_groups = read_now - {value["group_key"] for value in earlier}
    before: dict[str, dict[tuple, float]] = {}
    template: dict[str, dict] = {}
    for value in earlier:
        if value["group_key"] in read_now or value.get("group_kind") != "revenue_breakdown":
            continue
        before.setdefault(value["group_key"], {})[(value["kpi_key"], value["fiscal_year"], value["fiscal_period"])] = \
            _rounded(value["value"])
        template.setdefault(value["group_key"], value)
    moves: dict[str, str] = {}
    for group in new_groups:
        rows = {(r["kpi_key"], r["fiscal_year"], r["fiscal_period"]): _rounded(r["value"]) for r in records
                if r["group_key"] == group and r.get("group_kind") == "revenue_breakdown"}
        if not rows:
            continue
        matches = [old for old, lines in before.items()
                   if (shared := set(rows) & set(lines)) and 2 * len(shared) >= len(rows)
                   and all(rows[key] == lines[key] for key in shared)]
        if len(matches) == 1 and matches[0] not in moves.values():
            moves[group] = matches[0]
    if not moves:
        return records
    kept = []
    for record in records:
        old = moves.get(record["group_key"])
        if old is None:
            kept.append(record)
            continue
        model = template[old]
        kept.append({**record, "group_key": old, "group_label": model["group_label"], "group_order": model.get("group_order"),
                     "group_kind": model["group_kind"]})
    return kept


def _significant(value) -> int:
    digits = Decimal(repr(float(value))).normalize().as_tuple().digits
    return max(1, len(digits))


def rounding_of(rough, exact) -> bool:
    """Whether one figure is another rounded to fewer significant digits (5 for 5.25; 108,000 million for 107,592). Scale
    float noise is no digit: BNY's "$2.05" trillion stored as 2,049,999,999,999.9998 is $2,045 billion rounded."""
    rough, exact = float(f"{float(rough):.12g}"), float(f"{float(exact):.12g}")
    if rough == exact or not rough:
        return False
    places = _significant(rough)
    # Half a unit of the rough figure's last place either way: a filing rounds $2,045 billion up to "$2.05" trillion.
    step = Decimal(10) ** (Decimal(repr(abs(rough))).adjusted() - places + 1)
    return places < _significant(exact) and abs(Decimal(repr(exact)) - Decimal(repr(rough))) <= step / 2


def _differs(value, before) -> bool:
    """Apart by more than rounding (half a percent)."""
    value, before = float(value), float(before)
    return abs(value - before) > 0.005 * max(abs(value), abs(before))


def _figure(value) -> str:
    value = float(value)
    return f"{value:,.0f}" if value.is_integer() else f"{value:,}"


# What a stored row is: a held row equal to the control plane's in these is not sent again.
_STORED_FIELDS = ("value", "validation_status", "method", "unit", "currency", "notes", "locator", "source_accession",
                  "source_url", "period_end", "group_label", "group_kind", "group_order", "kpi_label", "kpi_order",
                  "reconciliation_error_pct")


def _changed(row, stored) -> bool:
    if stored is None:
        return True
    for field in _STORED_FIELDS:
        mine, theirs = row.get(field), stored.get(field)
        if field in ("value", "reconciliation_error_pct") and mine is not None and theirs is not None:
            if float(mine) != float(theirs):
                return True
        elif (mine or None) != (theirs or None):
            return True
    return False


def cell_copies(records: list[dict], listed: object) -> list[dict]:
    """A row a reading found that its list does not have, read from the very cell one of the list's KPIs of its group was
    read from in the same period, is that KPI's copy, not a line of its own: set aside, so it is never served beside it
    (UnitedHealthcare's "UnitedHealthcare Employer & Individual" row, stored again beside the list's Domestic)."""
    if not listed:
        return records
    def cell(record: dict) -> tuple | None:
        locator = record.get("locator") or {}
        if not isinstance(locator, dict) or locator.get("table") is None or locator.get("row") is None or locator.get("col") is None:
            return None
        return (record["group_key"], record["fiscal_year"], record["fiscal_period"], str(locator["table"]), int(locator["row"]), int(locator["col"]))
    owners = {cell(record): record for record in records if record["validation_status"] != "rejected"
              and (record["group_key"], record["kpi_key"]) in listed and cell(record) is not None}
    out = []
    for record in records:
        owner = owners.get(cell(record)) if (record["group_key"], record["kpi_key"]) not in listed else None
        if owner is not None and record["validation_status"] != "rejected" and float(owner["value"]) == float(record["value"]):
            record = {**record, "validation_status": "rejected",
                      "notes": [*(record.get("notes") or []), f"the same cell as {owner.get('kpi_label') or owner['kpi_key']}"]}
        out.append(record)
    return out
