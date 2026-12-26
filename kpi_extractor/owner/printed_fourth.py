"""A fourth quarter as the release prints it, in the owner-locked refresh.

A 10-K gives no fourth quarter: it is the year less the Q3 report's nine months. Each of those figures is rounded, so a
release that prints the quarter itself can differ from the difference by a unit (Martin Marietta's Specialties: FY 441 less
nine months 308 is 133 in the release's Table 3 and 132 from the rounded segment facts). The printed figure wins:

- a line with a release source whose release prints the Q4 within rounding of FY less nine months takes the printed one;
  rounding is half of the coarsest input's last digit, for each of the three cells (the year, the nine months, the quarter);
- a printed Q4 further than that from FY less nine months proves neither: the line goes to the hand-reading queue;
- a printed Q4 coarser than the facts FY less nine months is made of (a release in millions over XBRL to the thousand) only
  confirms them: the finer figure stays, and the printed one is never taken for more than it prints;
- a group takes its printed figures all or none: one line with no printed Q4 (or a coarser one), one that differs, or lines
  that no longer tie to the group's total leave the whole group on FY less nine months, and a group FY less nine months
  would not build (members no line maps, parts that do not tie) is no group the printed figures build. A printed Q4 is
  never partly applied.
- a line the owner marked as re-based (`rebased`: Builders FirstSource reclassifies its product categories in each filing, so
  the year is on a later basis than the nine months) takes its printed Q4 however far, when its whole group prints one that
  ties to the release's own total; else it goes to the hand-reading queue as any other;
- a printed Q4 the owner decided stands while FY less nine months is within that rounding: no hand read asks about it.
Lines with no release source, or whose release does not print the quarter, keep FY less nine months.
"""
from __future__ import annotations

from dataclasses import replace

from .periods import Period, Reading, _Docs
from .resolve import ONE
from .totals import mismatch
from .validate import _step, cell_of

_CELLS = 3  # the year, the nine months and the printed quarter, each rounded on its own


def rounding(reading: Reading, document=None) -> float:
    """What the reading is rounded to, in the stored unit: an XBRL fact's precision, a table cell's last printed digit at
    the table's scale (the scale itself where the cell is not at hand)."""
    locator = reading.found.locator or {}
    if reading.origin == "derived":
        nine = (locator.get("nine_months_source") or {}).get("precision") or 0.0
        return max(float(reading.scale), float(nine))
    cell = cell_of(document, reading.found)
    if cell is not None and reading.source is not None and hasattr(reading.source, "scale"):
        return (_step(cell[3]) or 1.0) * reading.source.scale
    return float(locator.get("precision") or reading.scale or 1.0)


def within_rounding(printed: float, derived: float, units: list[float]) -> bool:
    return abs(printed - derived) <= 0.5 * max(units) * _CELLS + 1e-9 * max(abs(printed), abs(derived))


class PrintedFourths:
    """The printed-fourth-quarter part of OwnerRefresh (a mixin: it reads the refresh's sources and readers)."""

    def _printed_fourths(self, period: Period, docs: _Docs, chosen: dict[str, Reading], lines: dict,
                         duration: str) -> tuple[dict[str, Reading], dict[str, str], dict[str, str]]:
        """The fourth quarter's lines that take the release's printed figure (their readings), the lines held because the
        printed figure is further from FY less nine months than rounding (why), and the groups left on FY less nine months
        although a line of them prints its quarter (why). Nothing here changes `chosen`."""
        applied: dict[str, Reading] = {}
        held: dict[str, str] = {}
        kept: dict[str, str] = {}
        release = docs.release_of_year
        if period.fiscal_period != "Q4" or duration != "quarter" or not docs.annual or release is None:
            return applied, held, kept
        derived = {key: reading for key, reading in chosen.items() if reading.origin == "derived" and reading.found.status == ONE}
        for group in sorted({lines[key].group for key in derived}):
            keys = [key for key in derived if lines[key].group == group]
            printed: dict[str, Reading] = {}
            for key in keys:
                mapping = self.sources.line(lines[key].group, lines[key].kpi)
                if mapping is not None and mapping.release is not None:
                    got = self._read(mapping.release, release, period.end, "quarter", "release")
                    if got.found.status == ONE:
                        printed[key] = got
            if not printed:
                continue
            document = self._doc_of(release)
            far = {}
            for key, got in printed.items():
                units = [rounding(derived[key]), rounding(got, document)]
                if not within_rounding(got.found.value, derived[key].found.value, units):
                    far[key] = (f"held: the release prints {got.found.value:,.0f} for {period.label}, FY less nine months "
                                f"gives {derived[key].found.value:,.0f}, further apart than rounding: read it by hand")
            rebased = bool(far) and all((self.sources.line(lines[key].group, lines[key].kpi)).rebased for key in far)
            if far and not rebased:
                held.update(far)
                continue
            if why := self._unbuilt(group, period, docs, chosen, lines, duration, keys, printed, derived, document, rebased):
                held.update({key: f"{reason} ({why})" for key, reason in far.items()} if rebased else {})
                kept[group] = why
                continue
            applied.update({key: replace(got, fourth=f"{derived[key].found.value:,.0f}", rebased=key in far)
                            for key, got in printed.items()})
        return applied, held, kept

    def _unbuilt(self, group: str, period: Period, docs: _Docs, chosen: dict[str, Reading], lines: dict, duration: str, keys: list[str],
                 printed: dict[str, Reading], derived: dict[str, Reading], document, rebased: bool) -> str | None:
        """Why the group does not take its printed fourth quarters; None where it does."""
        if not rebased and any(rounding(got, document) > rounding(derived[key]) for key, got in printed.items()):
            return f"a printed {period.label} is coarser than the facts FY less nine months is made of, so they stay"
        if why := self._derived_group_problem(group, period, docs, chosen, lines, duration):
            return f"FY less nine months does not build {group} ({why}), so the printed {period.label} lines do not either"
        if len(printed) < len(keys):
            return (f"{', '.join(sorted(set(keys) - set(printed)))} print no {period.label} in the release, so "
                    f"the group stays on FY less nine months")
        trial = {**chosen, **printed}
        total = self._printed_total(group, period, docs, trial, duration) if not rebased else \
            self._total(group, "release", period, docs, trial, duration)
        parts = [reading for key, reading in trial.items() if lines[key].group == group]
        if total is None:
            return f"no release total ties the printed {period.label} lines of a re-based group" if rebased else None
        if total.found.status != ONE or total.remainder_problem:
            return f"the printed {period.label} lines' total is not read as one figure, so the group stays on FY less nine months"
        if why := mismatch(sum(r.found.value for r in parts), parts, total):
            return f"the printed {period.label} lines do not tie ({why}), so the group stays on FY less nine months"
        return None

    @staticmethod
    def _printed_fourth_stands(reading: Reading, stored: dict) -> bool:
        """Whether FY less nine months is within rounding of the printed fourth quarter the owner decided: the same quarter
        (Deere's Q4 2026 release prints 1,368 of finance income, its 10-K's year less nine months gives 1,367)."""
        locator = stored.get("locator") or {}
        worked_out = stored.get("method") == "derived" or locator.get("derived_from") or locator.get("derived_as")
        return (reading.origin == "derived" and not worked_out
                and within_rounding(float(stored["value"]), reading.found.value, [rounding(reading)]))

    def _printed_total(self, group: str, period: Period, docs: _Docs, chosen: dict[str, Reading], duration: str) -> Reading | None:
        """The total a group of printed fourth quarters ties to: the release's, or where none is mapped the report's year
        less nine months."""
        total = self._total(group, "release", period, docs, chosen, duration)
        return total if total is not None else self._total(group, "derived", period, docs, chosen, duration)

    def _derived_group_problem(self, group: str, period: Period, docs: _Docs, chosen: dict[str, Reading], lines: dict,
                               duration: str) -> str | None:
        """Why the group's lines, read as FY less nine months, would not be built (the refresh's own tie and member checks);
        None where they would be. The printed figures only replace the figures of a group that is built."""
        members = {key: lines[key] for key in chosen if lines[key].group == group}
        parts = [chosen[key] for key in members]
        total = self._total(group, "derived", period, docs, chosen, duration)
        if total is None:
            new = self._new_members(group, members, docs, period, duration)
            return f"the filing tags members no line maps: {', '.join(new[:3])}" if new else None
        if total.found.status != ONE or total.remainder_problem:
            return "its total is not read as one figure"
        return mismatch(sum(r.found.value for r in parts), parts, total)
