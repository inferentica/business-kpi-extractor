"""Reorganized tables in the owner-locked refresh: the old lines a reorganization replaced give way to its reprint.

The owner's rule (2026-11-29): a segment reorganization continues the same table. The new segments' lines start where
the filer set them up; the old lines keep the periods the new segments have not reprinted yet (BABA's revenue by
segment: the old China E-commerce Group lines hold FY2026 Q3-Q4 until the fiscal 2027 releases reprint them). The spec
records which old lines were replaced, and by which new ones (business_kpi_specs.names.<group>.replaced):
    {"since": "2027-Q1", "lines": [old kpi keys], "by": [new kpi keys], "note": "..."}

With that record, and only with it:
- A new filing's year-ago column for a period the old lines still hold is read for the new lines from their own sources
  (the reprint). It is written only when every new line gives one figure and the table ties to its total there;
  otherwise it goes to the hand-reading queue. This is the one write into an owner-built period: into lines that hold
  nothing there, which the owner's merge left marked "not printed yet" for this.
- Once a new line holds a verified figure for a period an old line it replaces also holds, the old figure is retired:
  owner-rejected with a note naming the reprinting filing, and the new lines' marks for the period removed
  (public.kpi_retire_replaced, which refuses anything the record does not cover). Never deleted.
A replacement with `preserve_history: true` excludes predecessor lines from current refresh and skips comparative
reprints and retirements. Existing records retain the default reprint policy.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..sources.base import FilingRef
from .periods import HandRead, OwnerPlan, Period, Reading, _Docs, _day, period_kind, report_source
from .resolve import ONE
from .sources import LineRef
from .totals import mismatch, tied


@dataclass(frozen=True)
class Replacement:
    group: str
    since: str
    lines: frozenset[str]  # the old lines replaced
    by: frozenset[str]  # the new lines replacing them (continuing lines are in neither)
    preserve_history: bool = False


def replacements(spec: dict | None) -> dict[str, list[Replacement]]:
    """The spec's replacement records by group. An entry without old and new lines is not one."""
    out: dict[str, list[Replacement]] = {}
    names = (spec or {}).get("names") or {}
    if not isinstance(names, dict):
        return out
    for group, named in names.items():
        entries = named.get("replaced") if isinstance(named, dict) else None
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            lines = frozenset(k for k in entry.get("lines") or [] if isinstance(k, str) and k)
            by = frozenset(k for k in entry.get("by") or [] if isinstance(k, str) and k)
            if lines and by and not lines & by:
                out.setdefault(group, []).append(Replacement(
                    group, str(entry.get("since") or ""), lines, by, entry.get("preserve_history") is True))
    return out


def retire_note(ref: FilingRef | None, accession: str) -> str:
    named = f"{ref.form} {ref.accession} (filed {ref.filed.isoformat()})" if ref is not None else accession
    return f"Replaced by the reprint on the new segments in {named}"[:300]


class Reprints:
    """Mixin for OwnerRefresh: the reprint of a replaced period and the retirement of its old figures."""

    @property
    def replaced(self) -> dict[str, list[Replacement]]:
        if not hasattr(self, "_replaced"):
            self._replaced = replacements(self.spec)
        return self._replaced

    def _standing(self, group: str, fiscal_year: str, fiscal_period: str) -> dict[str, dict]:
        return {v["kpi_key"]: v for v in self.values if v["group_key"] == group and v["fiscal_year"] == fiscal_year
                and v["fiscal_period"] == fiscal_period}

    def _reprint(self, plan: OwnerPlan, period: Period, docs: _Docs, lines: dict, duration: str) -> None:
        """The year-ago period's reprint on the new lines, where old lines the spec records as replaced still hold it."""
        if not self.replaced or not period.fiscal_year.isdigit():
            return
        ago_year = str(int(period.fiscal_year) - 1)
        for group, entries in sorted(self.replaced.items()):
            for entry in entries:
                if entry.preserve_history:
                    continue
                stored = self._standing(group, ago_year, period.fiscal_period)
                old = {kpi: row for kpi, row in stored.items() if kpi in entry.lines}
                # Only a period wholly on the old lines: one the new lines partly hold is the owner's (Review flags it).
                if not old or any(kpi in entry.by for kpi in stored):
                    continue
                group_lines = {line.kpi: line for line in lines.values() if line.group == group}
                new = {kpi: line for kpi, line in group_lines.items() if kpi in entry.by}
                if not new:
                    continue
                ago = Period(ago_year, period.fiscal_period, max(_day(row["period_end"]) for row in old.values()))
                self._reprint_entry(plan, ago, docs, group, entry, new, group_lines, old, duration)

    def _reprint_entry(self, plan, ago: Period, docs: _Docs, group: str, entry: Replacement, new: dict, group_lines: dict,
                       old: dict, duration: str) -> None:
        def hand(reason: str, ref: FilingRef | None = None):
            ref = ref or docs.newest()
            plan.hand.append(_hand_read(group, ago, f"reprint of {ago.label} on the new lines: {reason}", ref))

        # Q4 from an annual report is the year less nine months, which a year-ago column does not give: its release's
        # quarter column does, else it is read by hand.
        use_report = docs.report is not None and not (docs.annual and period_kind(ago.fiscal_period) == "quarter")
        origin, ref = ("report", docs.report) if use_report else ("release", docs.release)
        if ref is None:
            hand("no filing here prints the year-ago quarter's column")
            return
        continuing = {kpi: line for kpi, line in group_lines.items() if kpi not in entry.by and kpi not in entry.lines}
        readings: dict[str, Reading] = {}
        for kpi, line in {**new, **continuing}.items():
            mapping = self.sources.line(group, kpi)
            source = None if mapping is None else (report_source(mapping, ref) if origin == "report" else mapping.release)
            if source is None:
                if kpi in new:
                    hand(f"{kpi} has no {origin} source", ref)
                    return
                continue
            readings[kpi] = self._read(source, ref, ago.end, duration, origin)
        bad = [f"{kpi}: {reading.found.reason}" for kpi, reading in readings.items() if reading.found.status != ONE]
        if bad:
            hand("; ".join(bad), ref)
            return
        total = self._ago_total(group, origin, ref, ago, duration, readings)
        if total is None or total.found.status != ONE:
            hand("no total to tie it to" if total is None else f"the total could not be read ({total.found.reason})", ref)
            return
        parts = list(readings.values())
        # Continuing lines without a source in this filing count as stored.
        summed = sum(r.found.value for r in parts) + sum(float(row["value"]) for kpi, row in
                                                         self._standing(group, ago.fiscal_year, ago.fiscal_period).items()
                                                         if kpi in continuing and kpi not in readings)
        if why := mismatch(summed, parts, total):
            hand(why, ref)
            return
        if rejected := sorted(kpi for kpi in new if (group, kpi, ago.fiscal_year, ago.fiscal_period) in self.rejected):
            hand(f"the owner rejected {', '.join(rejected)} for {ago.label} before", ref)
            return
        # A release and then its report in one run: the report, the filing of record, takes the release's place.
        plan.rows[:] = [row for row in plan.rows if not (row["group_key"] == group and row["kpi_key"] in new
                                                         and row["fiscal_year"] == ago.fiscal_year
                                                         and row["fiscal_period"] == ago.fiscal_period)]
        for kpi, line in sorted(new.items()):
            row = tied(self._row(line, ago, readings[kpi], None, total.found.value, None), total)
            row["notes"].append(f"reprint of {ago.label} on the segments set up in {entry.since or 'the reorganization'}; "
                                f"replaces {', '.join(sorted(old))}")
            self._add_row(plan, row, line, readings[kpi], "recast")
        plan.log.append(f"{self.symbol}: {group} {ago.label} reprinted on {len(new)} new lines from {ref.form} {ref.accession}")

    def _ago_total(self, group: str, origin: str, ref: FilingRef, ago: Period, duration: str,
                   readings: dict[str, Reading]) -> Reading | None:
        mapping = self.sources.group(group)
        source = mapping.report_total if origin == "report" else mapping.release_total
        if origin == "report" and ref.form.upper() == "6-K" and mapping.interim_total is not None:
            source = mapping.interim_total
        if origin == "release" and mapping.release_remainder:
            return self._remainder_total(mapping, ref, ago.end, duration, list(readings.values()))
        if source is None:
            return None
        if isinstance(source, LineRef):
            return readings.get(source.line.split(".", 1)[-1])
        return self._read(source, ref, ago.end, duration, origin)

    def _retirements(self, plan: OwnerPlan, refs: dict[str, FilingRef]) -> None:
        """Old figures a verified new-line figure of this run replaces: retired, each with its note."""
        if not self.replaced:
            return
        seen: set[tuple] = {(r["group_key"], r["kpi_key"], r["fiscal_year"], r["fiscal_period"]) for r in plan.retire}
        for row in plan.rows:
            if row["validation_status"] != "verified":
                continue
            for entry in self.replaced.get(row["group_key"], []):
                if entry.preserve_history or row["kpi_key"] not in entry.by:
                    continue
                for kpi, old in sorted(self._standing(row["group_key"], row["fiscal_year"], row["fiscal_period"]).items()):
                    key = (row["group_key"], kpi, row["fiscal_year"], row["fiscal_period"])
                    if kpi in entry.lines and key not in seen:
                        seen.add(key)
                        plan.retire.append({"group_key": key[0], "kpi_key": kpi, "fiscal_year": key[2], "fiscal_period": key[3],
                                            "note": retire_note(refs.get(row["source_accession"]), row["source_accession"])})



def _hand_read(group: str, period: Period, reason: str, ref: FilingRef) -> HandRead:
    return HandRead(group, "", period.fiscal_year, period.fiscal_period, period.end.isoformat(), "hand", reason[:500],
                    ref.accession, ref.source_url)
