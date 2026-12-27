"""Group totals in the owner-locked refresh: the total a group's lines add up to in the filing being read, and whether
they do."""
from __future__ import annotations

from dataclasses import replace

from ..domain.derivation import less, rounded
from .fiscal_headers import fiscal_label
from .measure import ZERO
from .periods import Period, Reading, _Docs, is_interim
from .remainder import cell_key, less_remainder
from .resolve import NONE, ONE, Found
from .sources import GroupMapping, LineMapping, LineRef, TableSource


def mismatch(summed: float, parts: list[Reading], total: Reading) -> str | None:
    """Why lines adding up to `summed` do not tie to their total, within half the last printed digit of each line and of
    the total; None where they do."""
    scale = max([reading.scale for reading in parts] + [total.scale])
    printed = total.found.locator.get("total_printed", total.found.value)
    if abs(summed - total.found.value) <= max(0.51 * scale * (len(parts) + 1), 1e-6 * abs(printed)):
        return None
    if "total_remainder" in total.found.locator:
        rows = ", ".join(f"{e['row_label']} {e['value']:,.0f}" for e in total.found.locator["total_remainder"])
        return f"the lines add up to {summed:,.0f}, the total is {printed:,.0f} with {rows} beside them"
    return f"the lines add up to {summed:,.0f}, the total is {total.found.value:,.0f}"


def tied(row: dict, total: Reading | None) -> dict:
    """A row tied to a total less its remainder carries the evidence: `total` is the figure the lines add up to,
    `total_printed` the total as printed, `total_remainder` the rows between the two."""
    where = total.found.locator if total is not None and row["locator"].get("total") is not None else {}
    if "total_remainder" in where:
        row["locator"].update(total_printed=where["total_printed"], total_remainder=where["total_remainder"])
        rows = ", ".join(f"{e['row_label']!r} ({e['value']:,.0f})" for e in where["total_remainder"])
        row["notes"].append(f"tied to the filing's total {where['total_printed']:,.0f} with {rows}, which no line stores")
    return row


class GroupTotals:
    """The totals part of OwnerRefresh (a mixin: it reads the refresh's sources and readers)."""

    def _awaited(self, group: str, breakdown: bool, waiting: set[str], unread: set[str]) -> str | None:
        """Why a table's lines are held until its other lines are read; None where nothing is awaited, or where the lines
        add up to nothing: operating metrics of no mapped total stand on their own cells. Synchrony's 19 release metrics
        were held because its deposit split comes with the 10-Q, and the 10-Q, which does not give them, never freed them."""
        mapping = self.sources.group(group)
        if not breakdown and not (mapping.release_total or mapping.report_total or mapping.interim_total):
            return None
        if waiting:
            return f"held: {', '.join(sorted(waiting))} come with the report, so the lines are tied when it is read"
        if unread:
            return f"held: {', '.join(sorted(unread))} are read by hand, so the lines are not tied until they are"
        return None

    def _total(self, group: str, origin: str, period: Period, docs: _Docs, chosen: dict[str, Reading],
               duration: str) -> Reading | None:
        mapping = self.sources.group(group)
        release = docs.release_of_year
        if origin == "release" and mapping.release_remainder and release is not None:
            parts = [reading for key, reading in chosen.items() if key.split(".")[0] == group]
            return self._remainder_total(mapping, release, period.end if duration == "quarter" else
                                         release.period_end, duration, parts)
        source = mapping.report_total if origin in ("report", "derived") else mapping.release_total
        if origin == "report" and is_interim(docs.report) and mapping.interim_total is not None:
            source = mapping.interim_total
        if source is None:
            return None
        if isinstance(source, LineRef):
            return chosen.get(source.line)
        ref = release if origin == "release" else docs.report
        if ref is None:
            return None
        if origin == "derived" and period.fiscal_period == "H2":
            return self._second_half(source, period, docs, self._first_half_total(group, period.fiscal_year),
                                     why_not=f"no H1 {period.fiscal_year} figures are stored for {group}")
        if origin == "derived":
            nine = mapping.interim_total if not isinstance(mapping.interim_total, LineRef) else None
            total = self._fourth(LineMapping(report=source, interim=nine), period, docs)
        else:
            total = self._read(source, ref, period.end if duration == "quarter" else ref.period_end, duration, origin)
        if mapping.report_remainder and origin in ("report", "derived") and source is mapping.report_total:
            return self._less_report_remainder(mapping, total, period, docs, ref, duration, origin)
        return total

    def _less_report_remainder(self, mapping: GroupMapping, total: Reading, period: Period, docs: _Docs, ref,
                               duration: str, origin: str) -> Reading:
        """The report total less the facts it holds that no line stores (`report_remainder`), each read as the total
        is (for a fourth quarter: the year less nine months). Any that cannot be read leaves the total unread."""
        if total.found.status != ONE:
            return total
        rows = []
        for source in mapping.report_remainder:
            got = (self._fourth(LineMapping(report=source), period, docs) if origin == "derived" else
                   self._read(source, ref, period.end if duration == "quarter" else ref.period_end, duration, origin))
            label = " + ".join(source.members.values()) or ", ".join(source.concepts)
            if got.found.status != ONE:
                why = f"report remainder {label}: {got.found.reason or 'not read'}"
                return replace(total, found=Found(NONE, reason=why, basis=True), remainder_problem=why)
            rows.append({"row_label": label, "value": got.found.value})
        value = rounded(less(total.found.value, [row["value"] for row in rows]), 2)
        locator = {**total.found.locator, "total_printed": total.found.value, "total_remainder": rows}
        return replace(total, found=replace(total.found, value=value, locator=locator))

    def _remainder_total(self, mapping: GroupMapping, ref, end, duration: str, parts: list[Reading]) -> Reading:
        """A release total less its remainder rows (owner/remainder.py). A total that cannot be read at all is reported as
        any total is; a remainder that cannot be, or has no table total to belong to, in `remainder_problem`."""
        source = mapping.release_total
        if not isinstance(source, TableSource):
            why = "a release remainder is mapped with no release table total to add it to"
            return Reading(Found(NONE, reason=why, basis=True), "release", ref, "", remainder_problem=why)
        total = self._read(source, ref, end, duration, "release")
        if total.found.status != ONE:
            return total
        taken = frozenset(cell_key(r.found) for r in parts if r.ref is not None and r.ref.accession == ref.accession)
        found = less_remainder(self._doc_of(ref), source, total.found, mapping.release_remainder, end, duration, taken,
                               fiscal_label(end, duration, self.values))
        return replace(total, found=found, remainder_problem=None if found.status == ONE else found.reason)


def unless_tied_zero(why: str | None, tie: float | None, parts: list[Reading], total: Reading | None) -> str | None:
    """Why a line is held, or None where all that speaks against it is that its figure is zero and the table's lines add
    up to the printed total with that zero, to the last digit printed: a dash is then the figure (IDEX's intersegment
    eliminations). A sum within rounding alone does not prove it: a small figure could be missing."""
    if not why or not why.endswith(f"({ZERO})") or tie is None or total is None:
        return why
    scale = max([reading.scale for reading in parts] + [total.scale])
    return None if abs(sum(reading.found.value for reading in parts) - tie) <= 0.01 * scale else why
