"""A line the filing does not print: its table's total less the table's other lines (`LineMapping.remainder`).

SBA Communications gives Brazil within its International site leasing revenue and nothing for the other countries, which
the owner stores as "Other International": International less Brazil. Such a line has no cell or fact of its own, so it is
worked out once every other line of its table and the table's total are read from the same filing (or, for a fourth
quarter, as the year less nine months), and its row is stored as derived, with the figures it came from.

It is worked out of verified figures only: another line missing, awaited, read by hand or ambiguous, a total not read, lines
above their total, or a member the filing tags beside the lines that no line maps (a second country printed on its own:
the remainder would then be another thing) leave it to a person, and with it the table, as any missing line does. At most
one line of a table is its remainder. The table then ties by construction, so nothing here is evidence that the other
lines are right: their own checks (owner/validate.py, the release beside the report) stay as they are."""
from __future__ import annotations

from ..domain.derivation import less, rounded
from .periods import Period, Reading, _Docs, report_source
from .resolve import ONE, Found, new_members
from .sources import LineMapping, LineRef, XbrlSource


class RemainderLines:
    """The worked-out-line part of OwnerRefresh (a mixin: it reads the refresh's sources, readers and totals)."""

    def _is_remainder(self, line) -> bool:
        return (self.sources.line(line.group, line.kpi) or LineMapping()).remainder is not None

    def _remainder_lines(self, period: Period, docs: _Docs, lines: dict, chosen: dict[str, Reading],
                         missing: dict[str, tuple[str, bool]], waiting: set[str], duration: str) -> None:
        """Adds each remainder line of the period to `chosen`, or to `waiting` or `missing` with why."""
        for key, line in lines.items():
            if not self._is_remainder(line):
                continue
            others = [other for other, their in lines.items() if their.group == line.group and other != key]
            if any(other in waiting for other in others):
                waiting.add(key)
                continue
            got = self._remainder_line(line.group, others, period, docs, chosen, duration)
            if isinstance(got, Reading):
                chosen[key] = got
            else:
                missing[key] = got

    def _remainder_line(self, group: str, others: list[str], period: Period, docs: _Docs, chosen: dict[str, Reading],
                        duration: str) -> Reading | tuple[str, bool]:
        what = "it is its table's total less the other lines"
        if not others or (unread := [other for other in others if other not in chosen or chosen[other].found.status != ONE]):
            return f"{what}, and {', '.join(unread) if others else 'the table has no other line'} is not read as one figure", False
        parts = [chosen[other] for other in others]
        if len({(part.origin, part.fourth is not None) for part in parts}) > 1:
            return f"{what}, and those are read from different filings", False
        first = parts[0]
        total = (self._printed_total(group, period, docs, chosen, duration) if first.fourth is not None
                 else self._total(group, first.origin, period, docs, chosen, duration))
        if total is None or total.found.status != ONE or total.remainder_problem:
            why = "no total is mapped" if total is None else total.remainder_problem or total.found.reason or "it is ambiguous"
            return f"{what}, and the total is not read as one figure ({why})", False
        if new := self._beside(group, others, period, docs, duration):
            return f"{what}, and the filing tags members no line maps: {', '.join(new[:3])}", True
        value = rounded(less(total.found.value, [part.found.value for part in parts]), 2)
        scale = max([total.scale, *(part.scale for part in parts)])
        if value * total.found.value < 0 and abs(value) > scale:
            return f"{what}, and those are more than the total ({total.found.value:,.0f})", True
        inputs = [{"period": period.label, "line": name, "value": reading.found.value, "source": reading.where,
                   **({"accession": reading.ref.accession, "filing": reading.ref.accession, "form": reading.ref.form}
                      if reading.ref else {})}
                  for name, reading in [("total", total), *zip(others, parts)]]
        locator = {"derived_as": "total less the other lines", "derived_from": inputs}
        where = f"the total {total.found.value:,.0f} ({total.where}) less {', '.join(others)}"
        return Reading(Found(ONE, value, locator=locator), first.origin, first.ref, where, scale, worked_out=True)

    def _beside(self, group: str, others: list[str], period: Period, docs: _Docs, duration: str) -> list[str]:
        """Members the report tags beside the lines, inside the total, that no line maps. The total's own members count as
        what the lines share: with one other line alone (Brazil), a second country would otherwise look like another table's."""
        total = self.sources.group(group).report_total
        if isinstance(total, LineRef):  # another table's line: what that line reads in the report
            total = report_source(self.sources.lines.get(total.line) or LineMapping(), docs.report)
        sources = [source for other in others if (mapping := self.sources.lines.get(other)) is not None
                   and isinstance(source := report_source(mapping, docs.report), XbrlSource)]
        facts = self._facts_of(docs.report) if docs.report is not None and sources and isinstance(total, XbrlSource) else None
        if not facts:
            return []
        end = docs.report.period_end if docs.annual else period.end
        return new_members(facts, [*sources, total], self.sources.group(group).known_members, end, "fy" if docs.annual else duration)
