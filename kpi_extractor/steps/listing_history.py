"""A recent listing's history: its first reports' year-ago figures and its IPO prospectus."""
from __future__ import annotations

from dataclasses import replace
from datetime import date

from ..ai import Spec
from ..domain.fiscal import fiscal_label
from ..readers.prospectus import interim_quarters, prospectus_breakdowns, prospectus_segment_income, quarter_sections
from ..readers.release_breakdowns import line_key
from ..sources.base import FilingRef
from ..readers.segment_income import GROUP_KEY as INCOME_GROUP
from ..store import FilingReading
from .shared import AI_GROUP_PREFIX, _DONE, continued

_PROSPECTUS_READER = "prospectus reader 2"  # 2: segment income too


class ListingHistory:
    """A recent listing's history: its first reports' year-ago figures and its IPO prospectus."""

    def _prospectus(self, company, reports: list[FilingRef]) -> FilingRef | None:
        try:
            return self.source.prospectus(company, min((ref.filed for ref in reports), default=None))
        except Exception as error:  # noqa: BLE001 - the history is extra; the company is read without it
            self.log(f"{self.symbol}: prospectus not found ({type(error).__name__}: {error})"[:300])
            return None

    def _xbrl_groups(self) -> dict[str, list[dict]]:
        """Each XBRL breakdown's lines in its latest quarter (subtotal groups left out)."""
        latest: dict[str, tuple[str, str]] = {}
        rows = [value for value in self.values.values() if value["method"] == "xbrl" and value["validation_status"] == "verified"
                and value["fiscal_period"] != "FY" and not value["group_key"].endswith("_levels")
                and not value["group_key"].startswith(AI_GROUP_PREFIX) and value["group_key"] != INCOME_GROUP]
        for value in rows:
            latest[value["group_key"]] = max(latest.get(value["group_key"], ("", "")), (value["fiscal_year"], value["fiscal_period"]))
        groups: dict[str, list[dict]] = {}
        for value in rows:
            if (value["fiscal_year"], value["fiscal_period"]) == latest[value["group_key"]]:
                groups.setdefault(value["group_key"], []).append(value)
        return groups

    def _held(self, group: str, quarter: tuple[str, str]) -> bool:
        return any(value["group_key"] == group and (value["fiscal_year"], value["fiscal_period"]) == quarter
                   and value["validation_status"] != "rejected" for value in self.values.values())

    def _year_ago_quarters(self) -> list[dict]:
        """A company's first reports give each breakdown's year-ago quarter (SpaceX's Q2 2026 10-Q, Q2 2025): kept when
        every line has one and they add up to the year-ago total, for a quarter the company never reported.

        A year none of whose quarters is held is opened only whole: with the year-ago quarter of every quarter the year
        after holds. A quarter's year-ago column is optional metadata (a hand-filled quarter does not carry it), so one
        quarter alone of a year the company reported in full was only the edge of the history read, not its first
        reports: Nvidia's FY2016 Q1 came back beside a FY2017 whose Q2 and Q3 were filled by hand, leaving a year with
        three quarters missing (2026-12-10)."""
        records = self._year_ago_candidates()
        held_quarters = {(v["group_key"], v["fiscal_year"]) for v in self.values.values()
                         if v["validation_status"] != "rejected" and v["fiscal_period"] != "FY"}
        reported: dict[tuple[str, str], set[str]] = {}
        for v in self.values.values():
            if v["method"] == "xbrl" and v["validation_status"] == "verified" and v["fiscal_period"] in ("Q1", "Q2", "Q3"):
                reported.setdefault((v["group_key"], v["fiscal_year"]), set()).add(v["fiscal_period"])
        found: dict[tuple[str, str], set[str]] = {}
        for record in records:
            found.setdefault((record["group_key"], record["fiscal_year"]), set()).add(record["fiscal_period"])
        partial = {(group, year) for (group, year), periods in found.items() if (group, year) not in held_quarters
                   and not reported.get((group, str(int(year) + 1)), set()) <= periods}
        if partial:
            self.log(f"{self.symbol}: year-ago quarters not added for {sorted(partial)}: the years after hold quarters "
                     "without them, so the year would be partial")
        records = [r for r in records if r["fiscal_period"] == "FY" or (r["group_key"], r["fiscal_year"]) not in partial]
        records = self._without_gaps(records)
        if records:
            self.log(f"{self.symbol}: {len(records)} year-ago values from the first reports' comparatives")
        return records

    def _without_gaps(self, records: list[dict]) -> list[dict]:
        """In a year that already holds quarters, a year-ago quarter comes back only when it leaves no quarter missing
        between it and them (quarters coming back in the same run count). Oracle's Q1 FY2015 came back from its Q1
        FY2016 report beside a held Q3 FY2015, while Q2 FY2016's report, whose year-ago column gives Q2 FY2015, was on
        another basis: Q2 FY2015 was left missing inside the history (2026-12-15). A year not yet open is the partial
        check's (above): a recent listing's first year opens with the quarters its first reports give."""
        order = {"Q1": 1, "Q2": 2, "Q3": 3, "Q4": 4}
        held: dict[tuple[str, str], set[int]] = {}
        for v in self.values.values():
            if v["validation_status"] != "rejected" and v["fiscal_period"] in order:
                held.setdefault((v["group_key"], str(v["fiscal_year"])), set()).add(order[v["fiscal_period"]])
        kept = list(records)
        while True:
            have = {key: set(quarters) for key, quarters in held.items()}
            for r in kept:
                if r["fiscal_period"] in order:
                    have.setdefault((r["group_key"], str(r["fiscal_year"])), set()).add(order[r["fiscal_period"]])
            gapped = []
            for r in kept:
                key = (r["group_key"], str(r["fiscal_year"]))
                if r["fiscal_period"] not in order or not held.get(key):
                    continue
                at, quarters = order[r["fiscal_period"]], held[key]
                between = range(at + 1, min(q for q in quarters if q > at)) if any(q > at for q in quarters) else \
                    range(max(quarters) + 1, at)
                if any(q not in have[key] for q in between):
                    gapped.append(r)
            if not gapped:
                break
            self.log(f"{self.symbol}: year-ago quarters not added, they would leave a missing quarter inside the year: "
                     f"{sorted({(r['group_key'], r['fiscal_year'], r['fiscal_period']) for r in gapped})}")
            kept = [r for r in kept if r not in gapped]
        return kept

    def _year_ago_candidates(self) -> list[dict]:
        records: list[dict] = []
        by_quarter: dict[tuple[str, str, str], list[dict]] = {}
        for value in self.values.values():
            # Years too: a first 10-K's comparative year lets the year before's Q4 be worked out from its quarters.
            if (value["method"] == "xbrl" and value["validation_status"] == "verified"
                    and not value["group_key"].endswith("_levels") and not value["group_key"].startswith(AI_GROUP_PREFIX)):
                by_quarter.setdefault((value["group_key"], value["fiscal_year"], value["fiscal_period"]), []).append(value)
        for (group, year, period), lines in by_quarter.items():
            before = (str(int(year) - 1), period)
            priors = [(line.get("locator") or {}).get("prior") for line in lines]
            total = next((t for line in lines if isinstance(t := (line.get("locator") or {}).get("prior_total"), (int, float))), None)
            if self._held(group, before) or total is None or not all(isinstance(prior, (int, float)) for prior in priors):
                continue
            if abs(sum(priors) - total) > abs(total) * 0.001:
                continue
            end = date.fromisoformat(str(lines[0]["period_end"])[:10])
            end = end.replace(year=end.year - 1, day=min(end.day, 28 if end.month == 2 else end.day))
            for line, prior in zip(lines, priors):
                records.append({**line, "fiscal_year": before[0], "period_end": end.isoformat(), "value": float(prior),
                                "reconciliation_error_pct": (sum(priors) - total) / total if total else None,
                                "notes": [f"the year-ago figure in the report for {period} {year}"],
                                "locator": {"total": total, "member": (line.get("locator") or {}).get("member"), "year_ago": True,
                                            **({"line": True} if (line.get("locator") or {}).get("line") else {})}})
        return records

    def _read_prospectus_breakdowns(self, ref: FilingRef) -> tuple[FilingReading | None, dict[tuple[str, str], str]]:
        """Each XBRL breakdown for every period the prospectus's tables give it, for periods the company never reported
        (see prospectus.py). Read once; the full years let the last pre-listing Q4 be worked out. Also gives the lines the
        prospectus calls by another name (group, its name) → today's key."""
        previous = self.filings.get(ref.accession) or {}
        if previous.get("status") in _DONE and _PROSPECTUS_READER in (previous.get("notes") or []):
            return None, {}
        try:
            document = self._code_document(ref)
            records: list[dict] = []
            renamed: dict[tuple[str, str], str] = {}  # (group, the prospectus's name) → the line it is today
            for group, lines in self._xbrl_groups().items():
                reference = next((t for line in lines if isinstance(t := (line.get("locator") or {}).get("total"), (int, float))), None)
                if not reference:
                    continue
                members = {line["kpi_key"]: line["kpi_label"] for line in lines}
                templates = {line["kpi_key"]: line for line in lines}
                for period, found in prospectus_breakdowns(document, members, float(reference)).items():
                    for member, label in found.rows.items():
                        if line_key(label) not in (member, line_key(templates[member]["kpi_label"])):
                            renamed[(group, line_key(label))] = member
                    try:
                        quarter = fiscal_label(period.end, self.profile.fiscal_year_end, annual=period.annual, year_offset=self.offset)
                    except Exception:  # noqa: BLE001 - a period off the company's calendar
                        continue
                    if self._held(group, quarter):
                        continue
                    for member, value in found.values.items():
                        template = templates[member]
                        records.append(self._record(
                            group_key=group, group_label=template["group_label"], group_kind=template["group_kind"],
                            group_order=template["group_order"], kpi_key=member, kpi_label=template["kpi_label"],
                            kpi_order=template["kpi_order"], unit="currency", value=value, currency=template.get("currency"),
                            method="xbrl", validation_status="verified",
                            reconciliation_error_pct=(sum(found.values.values()) - found.total) / found.total if found.total else None,
                            notes=["from the IPO prospectus"], ref=ref, fiscal_year=quarter[0], fiscal_period=quarter[1],
                            period_end=period.end, locator={"total": found.total, "member": (template.get("locator") or {}).get("member"),
                                                            "prospectus": True, "table": found.table, "row": found.rows.get(member)},
                        ))
            records += self._prospectus_segment_income(document, ref, renamed)
            return FilingReading(ref, "processed" if records else "skipped", records=records,
                                 notes=[_PROSPECTUS_READER, f"{len(records)} breakdown figures from the IPO prospectus"]), renamed
        except Exception as error:  # noqa: BLE001 - the history is extra
            self.log(f"{self.symbol}: prospectus breakdowns not read ({type(error).__name__}: {error})"[:300])
            return None, {}

    def _prospectus_segment_income(self, document, ref: FilingRef, renamed: dict[tuple[str, str], str]) -> list[dict]:
        """Each segment's income from operations for the periods the prospectus's per-segment tables give (SpaceX's Q1s
        and full years), for periods the company never reported; its name for a renamed segment joins the series."""
        rows = [value for value in self.values.values() if value["method"] == "xbrl" and value["validation_status"] == "verified"
                and value["group_key"] == INCOME_GROUP and value["fiscal_period"] != "FY"]
        if not rows:
            return []
        latest = max((value["fiscal_year"], value["fiscal_period"]) for value in rows)
        lines = {value["kpi_key"]: value for value in rows if (value["fiscal_year"], value["fiscal_period"]) == latest}
        names = {name: member for (_group, name), member in renamed.items()}
        records = []
        for period, found in prospectus_segment_income(document, {key: line["kpi_label"] for key, line in lines.items()}, names).items():
            for member, name in found.names.items():
                if line_key(name) not in (member, line_key(lines[member]["kpi_label"])):
                    renamed[(INCOME_GROUP, line_key(name))] = member
            try:
                quarter = fiscal_label(period.end, self.profile.fiscal_year_end, annual=period.annual, year_offset=self.offset)
            except Exception:  # noqa: BLE001 - a period off the company's calendar
                continue
            if self._held(INCOME_GROUP, quarter):
                continue
            for member, value in found.values.items():
                template = lines[member]
                records.append(self._record(
                    group_key=INCOME_GROUP, group_label=template["group_label"], group_kind=template["group_kind"],
                    group_order=template["group_order"], kpi_key=member, kpi_label=template["kpi_label"],
                    kpi_order=template["kpi_order"], unit="currency", value=value, currency=template.get("currency"),
                    method="xbrl", validation_status="verified", reconciliation_error_pct=None,
                    notes=["from the IPO prospectus"], ref=ref, fiscal_year=quarter[0], fiscal_period=quarter[1],
                    period_end=period.end, locator={"member": (template.get("locator") or {}).get("member"), "prospectus": True,
                                                    "table": found.tables[member], "row_label": found.names[member]},
                ))
        return records

    def _join_prospectus_names(self, renamed: dict[tuple[str, str], str]) -> list[dict]:
        """A line renamed after listing is one series under today's name: the prospectus's row the line was matched to
        (SpaceX's "AI", today "SI") names the reports' earlier key for it, when the two never share a quarter."""
        records = []
        for (group, old), new in renamed.items():
            rows = [v for v in self.values.values() if v["group_key"] == group and v["validation_status"] != "rejected"]
            before = [v for v in rows if v["kpi_key"] == old]
            current = [v for v in rows if v["kpi_key"] == new]
            if not before or not current or {(v["fiscal_year"], v["fiscal_period"]) for v in before} & {
                    (v["fiscal_year"], v["fiscal_period"]) for v in current}:
                continue
            for value in before:
                records += continued(value, {**value, "kpi_key": new, "kpi_label": current[0]["kpi_label"],
                                             "notes": [*(value.get("notes") or []), f"named {value['kpi_label']} then"]},
                                     current[0]["kpi_label"])
        if records:
            self.log(f"{self.symbol}: {len(records) // 2} values joined to the line they were renamed to")
        return records

    def _read_prospectus_quarters(self, ref: FilingRef, releases: list[FilingRef], spec: Spec, version: int) -> None:
        """The KPI list read from the prospectus, as from a release, for its latest interim quarter and the year before
        (SpaceX's Starlink subscribers, launches and mass to orbit for Q1 2026 and Q1 2025), when no release gave them.
        Each quarter is its own reading of the prospectus, recorded once."""
        try:
            document = self._code_document(ref)
        except Exception as error:  # noqa: BLE001
            self.log(f"{self.symbol}: prospectus not read ({type(error).__name__}: {error})"[:300])
            return
        covered = {ref.period_end for ref in releases if ref.period_end}
        for end in interim_quarters(document)[:2]:
            if any(abs((end - other).days) <= 10 for other in covered):
                continue
            year, period = fiscal_label(end, self.profile.fiscal_year_end, year_offset=self.offset)
            quarter = replace(ref, accession=f"{ref.accession}-{year}{period}", period_end=end)
            if (self.filings.get(quarter.accession) or {}).get("status") in _DONE:
                continue
            labels = [kpi.label for group in spec.groups for kpi in group.kpis]
            self._documents[quarter.accession] = quarter_sections(document, labels, end)
            self._read_and_record_release(quarter, spec, version)
