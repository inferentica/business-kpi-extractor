"""Backfill of the owner-built companies' line sources (business_kpi_specs.sources), written behind the owner's Allow.

    python -m kpi_extractor.owner.backfill --state owner_state.json [--symbols DELL,IBM] \
        --out owner_sources --sql owner_sources/backfill.sql

`owner_state.json` is a read-only export of the owner specs and their owner-decided rows (see docs/owner-locked-refresh.md
for the query). For each company the backfill reads its recent filings from SEC (no AI, no writes anywhere), proves each
line's source against the stored figures (owner/derive.py), then replays the newest quarter through the refresh itself
and compares what it would write with what the owner stored. It writes, per company, owner_sources/<SYMBOL>.json and a
report of the lines it could not map; and one SQL file of updates. Nothing reaches the database until the owner runs
that file.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta
from pathlib import Path

from ..documents.document import parse_document
from .foreign import interim_reviews, plain_text, results_releases
from .derive import CHECKED, Evidence, LineResult, derive_line, derive_total, sources_from
from .refresh import _QUARTERS, OwnerRefresh, _day, differs
from .resolve import facts_of, new_members
from .sources import GroupMapping, XbrlSource, parse_sources
from .validate import group_problems


class Filings:
    """A company's recent filings from SEC, read once each."""

    def __init__(self, symbol: str, since, log=print):
        from ..sources import source
        from ..sources.sec import configure_identity
        configure_identity()
        self.source, self.log = source(), log
        self.company = self.source.open_company(symbol)
        self._facts: dict = {}
        self._documents: dict = {}
        self._texts: dict = {}
        self.reports = sorted(self.source.periodic_reports(self.company, since)
                              + self.source.interim_reports(self.company, since), key=lambda ref: ref.filed)
        for ref in self.reports:
            reported = getattr(ref.filing, "period_of_report", None)
            if ref.period_end is None and reported:
                ref.period_end = _day(reported)
        listed = self.source.earnings_releases(self.company, since)
        self.reports = sorted(self.reports + interim_reviews(listed, self.reports, self.texts), key=lambda ref: ref.filed)
        self.releases = sorted([ref for ref in listed if ref.confirmed] + results_releases(
            listed, self.reports, self.facts, self.text), key=lambda ref: ref.filed)

    def by_accession(self, accession: str):
        return next((ref for ref in [*self.reports, *self.releases] if ref.accession == accession), None)

    def near(self, end, role: str):
        refs = self.releases if role == "earnings_release" else self.reports
        return next((ref for ref in reversed(refs) if ref.period_end and abs(ref.period_end - end) <= timedelta(days=10)), None)

    def facts(self, ref):
        if ref.role != "periodic_report":
            return None
        if ref.accession not in self._facts:
            try:
                xbrl = self.source.tagged_facts(ref)
                self._facts[ref.accession] = None if xbrl is None else facts_of(xbrl.facts.to_dataframe())
            except Exception as error:  # noqa: BLE001
                self.log(f"  {ref.accession}: XBRL not read ({type(error).__name__})")
                self._facts[ref.accession] = None
        return self._facts[ref.accession]

    def document(self, ref):
        if ref.accession not in self._documents:
            try:
                if ref.role == "earnings_release" or ref.exhibits:
                    document = None
                    for index, exhibit in enumerate(ref.exhibits[:6]):
                        raw = self.source.exhibit_html(exhibit)
                        if raw:
                            part = parse_document(raw, exhibit.url, prefix=f"{chr(65 + index)}_")
                            document = part if document is None else (document.extend(part) or document)
                else:
                    document = parse_document(self.source.report_html(ref), ref.source_url)
            except Exception as error:  # noqa: BLE001
                self.log(f"  {ref.accession}: not read ({type(error).__name__})")
                document = None
            if document is not None:
                document.set_period(ref.period_end)
            self._documents[ref.accession] = document
        return self._documents[ref.accession]

    def texts(self, ref) -> list[str]:
        """A 6-K's exhibits as plain text, for telling a foreign filer's reports and results 6-Ks apart (owner/foreign.py)."""
        if ref.accession not in self._texts:
            try:
                self._texts[ref.accession] = [plain_text(raw) for exhibit in ref.exhibits[:6]
                                              if (raw := self.source.exhibit_html(exhibit))]
            except Exception as error:  # noqa: BLE001
                self.log(f"  {ref.accession}: not read ({type(error).__name__})")
                self._texts[ref.accession] = []
        return self._texts[ref.accession]

    def text(self, ref) -> str:
        return " ".join(self.texts(ref))

    def evidence(self, row: dict, ref) -> Evidence:
        return Evidence(row, ref, lambda: self.facts(ref), lambda: self.document(ref))


def _quarter_rows(rows: list[dict], key: str) -> list[dict]:
    own = [r for r in rows if f"{r['group_key']}.{r['kpi_key']}" == key and r.get("owner_decision") == "confirmed"
           and r.get("validation_status") == "verified"]
    return sorted(own, key=lambda r: r["period_end"], reverse=True)


def _total_pairs(group: str, members: list[str], evidence_of: dict[str, dict[str, list[Evidence]]],
                 rows: list[dict], origin: str) -> list[tuple[Evidence, float]]:
    """Total evidence for a group: locator.total across all members (not just the first), else confirmed period sums for breakdowns."""
    pairs: list[tuple[Evidence, float]] = []
    seen: set[tuple[str, str]] = set()
    for key in members:
        for item in evidence_of[key][origin]:
            period_key = (str(item.row["fiscal_year"]), str(item.row["fiscal_period"]))
            total = (item.row.get("locator") or {}).get("total")
            if total is not None and period_key not in seen:
                seen.add(period_key)
                pairs.append((item, float(total)))
    if pairs or not any(r.get("group_key") == group and r.get("group_kind") == "revenue_breakdown" for r in rows):
        return pairs
    # Fall back to the sum of confirmed sibling values per period when recent non-derived rows lack locator.total. The sum
    # takes every line the owner stored for the period, stopped lines too: a total printed while a line still reported
    # (MDT's Diabetes operating profit, to Q3 FY2026) includes it, so the current lines alone would not reproduce it.
    by_period: dict[tuple[str, str], dict[str, float]] = {}
    for r in rows:
        if r.get("group_key") == group and r.get("owner_decision") == "confirmed" and r.get("validation_status") == "verified":
            pk = (str(r["fiscal_year"]), str(r["fiscal_period"]))
            by_period.setdefault(pk, {})[f"{group}.{r['kpi_key']}"] = float(r["value"])
    member_set = set(members)
    for key in members:
        for item in evidence_of[key][origin]:
            pk = (str(item.row["fiscal_year"]), str(item.row["fiscal_period"]))
            if pk in seen or not member_set.issubset(by_period.get(pk, {})):
                continue
            seen.add(pk)
            pairs.append((item, sum(by_period[pk].values())))
    return pairs


def derive_company(symbol: str, spec: dict, rows: list[dict], filings: Filings, existing=None, log=print):
    refresh = OwnerRefresh(symbol, spec, rows, {}, facts=lambda ref: None, document=lambda ref: None)
    quarterly, annual = refresh.current_lines(), refresh.lines(annual=True)
    results: dict[str, LineResult] = {}
    evidence_of: dict[str, dict[str, list[Evidence]]] = {}
    for key, line in {**quarterly, **annual}.items():
        mine = _quarter_rows(rows, key)
        quarters = [r for r in mine if r["fiscal_period"] in _QUARTERS][:CHECKED]
        years = [r for r in mine if r["fiscal_period"] == "FY"][:2]
        releases = [filings.evidence(r, ref) for r in quarters if (ref := filings.near(_day(r["period_end"]), "earnings_release"))]
        reports = [filings.evidence(r, ref) for r in quarters if r["fiscal_period"] != "Q4" and r.get("method") != "derived"
                   and (ref := filings.near(_day(r["period_end"]), "periodic_report"))]
        if key in annual or line.cadence == "half":
            # A half-year line's code source is its annual report's year: its H1 is read by hand, its H2 is FY less H1.
            reports = [filings.evidence(r, ref) for r in years if (ref := filings.near(_day(r["period_end"]), "periodic_report"))]
            releases = []
        prior = existing.lines.get(key) if existing else None
        result = derive_line(line, releases, reports, prior, balance=line.template.get("group_kind") == "metric"
                             and not any(r["fiscal_period"] == "FY" for r in mine))
        results[key] = result
        evidence_of[key] = {"release": releases, "report": reports}
    groups: dict[str, GroupMapping] = {}
    for group in sorted({key.split(".")[0] for key in results}):
        members = [key for key in results if key.startswith(f"{group}.")]
        totals = {}
        for origin in ("release", "report"):
            pairs = _total_pairs(group, members, evidence_of, rows, origin)
            parts = {k: v[origin] for k, v in evidence_of.items()}
            prior = existing.groups.get(group) if existing else None
            totals[origin] = derive_total(group, parts, pairs, {}, origin, prior)
        fy_rows = any(r["fiscal_period"] == "FY" and r["group_key"] == group for r in rows)
        known = _known_members(group, members, results, evidence_of, rows, existing)
        # A remainder belongs to the release total it was mapped with: kept with it, dropped with it.
        prior = existing.groups.get(group) if existing else None
        rest = prior.release_remainder if prior and totals["release"] == prior.release_total else []
        groups[group] = GroupMapping(release_total=totals["release"], release_remainder=rest if totals["release"] else [],
                                     report_total=totals["report"], known_members=known, fy_rows=fy_rows)
    return results, groups


def fill_totals(rows: list[dict], filings: Filings, results: dict[str, LineResult], groups: dict[str, GroupMapping],
                log=print) -> list[str]:
    """Each breakdown side owner/validate.py's group_problems finds with no total, derived again from every stored period
    its filings cover (not only the newest few the lines were checked on), its source proven on those periods (owner/
    derive.py). A side still without one is returned, why included, for the owner: its figures will be held."""
    breakdowns = {r["group_key"] for r in rows if r.get("group_kind") == "revenue_breakdown"}
    left = []
    for group, origin, why in group_problems(sources_from(results, groups, ""), breakdowns):
        if origin == "remainder":
            left.append(why)
            continue
        members = [key for key in results if key.startswith(f"{group}.")]
        evidence_of: dict[str, dict[str, list[Evidence]]] = {}
        for key in members:
            mine = [r for r in _quarter_rows(rows, key) if r["fiscal_period"] in _QUARTERS]
            if origin == "release":
                found = [filings.evidence(r, ref) for r in mine if (ref := filings.near(_day(r["period_end"]), "earnings_release"))]
            else:
                found = [filings.evidence(r, ref) for r in mine if r["fiscal_period"] != "Q4" and r.get("method") != "derived"
                         and (ref := filings.near(_day(r["period_end"]), "periodic_report"))]
            evidence_of[key] = {"release": [], "report": [], origin: found}
        pairs = _total_pairs(group, members, evidence_of, rows, origin)
        total = derive_total(group, {k: v[origin] for k, v in evidence_of.items()}, pairs, {}, origin, None)
        if total is None:
            left.append(f"{why} (no total derived from {len(pairs)} stored periods)")
            continue
        update = {f"{origin}_total": total, **({"release_remainder": []} if origin == "release" else {})}
        groups[group] = groups[group].model_copy(update=update)
        log(f"  {group}: {origin} total derived and proven on {len(pairs)} stored periods")
    return left


def _known_members(group: str, members: list[str], results: dict[str, LineResult], evidence_of: dict, rows: list[dict],
                   existing) -> list[str]:
    """A metric group's members its newest report already tags beside its lines (SharkNinja's North America and Europe
    shares beside its US and UK lines): a chosen few KPIs, never a whole, so only a member tagged later is new. A
    breakdown's are left for the owner: a member it does not map may be a line it lacks."""
    prior = existing.groups.get(group) if existing else None
    if prior is not None and prior.known_members:
        return prior.known_members
    if any(r.get("group_key") == group and r.get("group_kind") != "metric" for r in rows):
        return []
    sources = [m.report for key in members if (m := results[key].mapping) is not None and isinstance(m.report, XbrlSource)
               and not m.report.instant]
    newest = next((e for key in members for e in evidence_of[key]["report"][:1] if e.facts), None)
    if not sources or newest is None:
        return []
    found = new_members(newest.facts, sources, [], newest.end, newest.duration)
    return sorted({member for entry in found for member in entry.split(" + ")}
                  - {member for source in sources for member in source.members.values()})


def replay(symbol: str, spec: dict, rows: list[dict], filings: Filings) -> dict:
    """The newest quarter, as the refresh would write it from its filings, against what the owner stored."""
    quarters = sorted({(r["period_end"], r["fiscal_year"], r["fiscal_period"]) for r in rows if r["fiscal_period"] in _QUARTERS
                       and r.get("owner_decision")})
    if not quarters:
        return {"period": None}
    end, year, period = quarters[-1]
    before = [r for r in rows if not (r["fiscal_year"] == year and r["fiscal_period"] == period)]
    stored = {(r["group_key"], r["kpi_key"]): float(r["value"]) for r in rows if r["fiscal_year"] == year
              and r["fiscal_period"] == period and r.get("owner_decision")}
    refs = [ref for ref in (filings.near(_day(end), "earnings_release"), filings.near(_day(end), "periodic_report")) if ref]
    plan = OwnerRefresh(symbol, spec, before, {}, facts=filings.facts, document=filings.document).plan(
        [ref for ref in refs if ref.role == "periodic_report"], [ref for ref in refs if ref.role == "earnings_release"])
    written = {(r["group_key"], r["kpi_key"]): r for r in plan.rows if (r["fiscal_year"], r["fiscal_period"]) == (year, period)}
    return {
        "period": f"{period} {year}", "stored": len(stored),
        "same": sorted(f"{g}.{k}" for (g, k), r in written.items() if (g, k) in stored and not differs(r["value"], stored[(g, k)])),
        "different": sorted(f"{g}.{k}: {r['value']:,.0f} vs {stored[(g, k)]:,.0f}" for (g, k), r in written.items()
                            if (g, k) in stored and differs(r["value"], stored[(g, k)])),
        "extra": sorted(f"{g}.{k}" for (g, k) in written if (g, k) not in stored),
        "not_written": sorted(f"{g}.{k}" for (g, k) in stored if (g, k) not in written),
        "held": sorted(f"{g}.{k}" for (g, k), r in written.items() if r["validation_status"] != "verified"),
        "hand": sorted(f"{h.group_key}.{h.kpi_key or '*'} ({h.kind})" for h in plan.hand),
    }


def sql_update(symbol: str, sources_json: str) -> str:
    tag = "owner_sources"
    assert f"${tag}$" not in sources_json
    return (f"update public.business_kpi_specs set sources = ${tag}${sources_json}${tag}$::jsonb\n"
            f" where symbol = '{symbol}' and status = 'active' and model = 'owner';\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--state", required=True, help="read-only export: {specs: [...], values: [...]}")
    parser.add_argument("--symbols", default="")
    parser.add_argument("--out", default="owner_sources")
    parser.add_argument("--sql", default="owner_sources/backfill.sql")
    parser.add_argument("--report", default=None, help="default: <out>/backfill_report.json")
    args = parser.parse_args(argv)
    state = json.loads(Path(args.state).read_text())
    wanted = {s.strip().upper() for s in args.symbols.split(",") if s.strip()}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    report = Path(args.report) if args.report else out / "backfill_report.json"
    statements, summary = [], []
    for spec in sorted(state["specs"], key=lambda s: s["symbol"]):
        symbol = spec["symbol"]
        if spec.get("model") != "owner" or (wanted and symbol not in wanted):
            continue
        rows = [r for r in state["values"] if r["symbol"] == symbol]
        print(f"{symbol}: {len(rows)} owner rows", flush=True)
        path = out / f"{symbol}.json"
        existing, problem = parse_sources(json.loads(path.read_text())) if path.exists() else (None, None)
        newest = max((_day(r["period_end"]) for r in rows), default=None)
        if newest is None:
            continue
        try:
            filings = Filings(symbol, newest - timedelta(days=500), log=print)
            results, groups = derive_company(symbol, spec, rows, filings, existing)
            untied = fill_totals(rows, filings, results, groups)
        except Exception as error:  # noqa: BLE001 - one company's failure is reported, the rest go on
            summary.append({"symbol": symbol, "error": f"{type(error).__name__}: {error}"[:300]})
            print(f"  failed: {error}", flush=True)
            continue
        sources = sources_from(results, groups, "derived 2026-11-25 by kpi_extractor.owner.backfill from the owner's "
                                                "stored figures and their filings" if existing is None else existing.derived_from)
        unmapped = {key: r.problem for key, r in results.items() if r.mapping is None}
        candidate = {**spec, "sources": json.loads(sources.model_dump_json(exclude_none=True))}
        check = replay(symbol, candidate, rows, filings)
        # A source the newest quarter disproves is no source: the line goes to the owner's list (Chevron's release gives
        # international production rounded; ISRG's report tables matched a footnote's figure in earlier quarters).
        for entry in check.get("different", []):
            key = entry.split(":", 1)[0]
            sources.lines.pop(key, None)
            unmapped[key] = f"the replay of {check['period']} gives{entry.split(':', 1)[1]} (stored): source dropped"
        text = sources.model_dump_json(indent=2, exclude_none=True)
        path.write_text(text + "\n")
        statements.append(f"-- {symbol}: {len(results) - len(unmapped)} of {len(results)} lines mapped; replay "
                          f"{check.get('period')}: {len(check.get('same', []))} same, {len(check.get('different', []))} different\n"
                          + sql_update(symbol, json.dumps(json.loads(text), separators=(",", ":"))))
        summary.append({"symbol": symbol, "lines": len(results), "mapped": len(results) - len(unmapped),
                        "unmapped": unmapped, "replay": check, "untied": untied,
                        "notes": {key: r.notes for key, r in results.items() if r.notes}})
        print(f"  {len(results) - len(unmapped)}/{len(results)} mapped; replay {check.get('period')}: "
              f"{len(check.get('same', []))} same, {check.get('different')}", flush=True)
        report.write_text(json.dumps(summary, indent=2) + "\n")
    Path(args.sql).write_text("-- Owner line sources (business_kpi_specs.sources). Run only with the owner's Allow.\n"
                              "begin;\n" + "\n".join(statements) + "commit;\n")
    report.write_text(json.dumps(summary, indent=2) + "\n")
    print(f"wrote {len(statements)} updates to {args.sql}; report in {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
