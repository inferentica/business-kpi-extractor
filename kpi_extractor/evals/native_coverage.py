"""Native-evidence coverage replay (Phase 2 A.1/A.5): how much of what the extractor reads today would publish natively.

For a documented sample of companies, the newest quarter's filings are read again OFFLINE by the real code paths, with
L5 publication on and a recording control plane (evals/native_drive.py), over SEC's own bytes fetched paced into the
shared source cache:
- owner-built companies: `OwnerRefresh` (owner/refresh.py) with the pipeline's own owner inputs (`_owner_facts`,
  `_owner_document`, `_owner_captured`), fed the company's stored spec, the values and filings stored BEFORE that
  quarter (the quarter's rows and filings left out, as if the filings were new), then `refresh.evidenced` and the publish
  step;
- automated companies: the report step `_read_report` (XBRL breakdowns -> `_l5_xbrl_records`) on the newest 10-Q/10-K,
  and the stored-cell path (`_l5_keep_exhibit` + `_l5_cell_records`) on the newest release's rows stored with a cell
  locator, then the publish step.
Per extraction path (steps/publish.py `path_of`) it reports the publish step's own outcomes (`coverage_summary`):
readings, evidence reproducible / partial (and why), reopened, in a built request, and each decision with its reason
(published, evidence_added, held:<reason>, refused, v1_only). `--requests-out` keeps every built request with each
observation's path, for the backend replay (quotiva-co/quotiva scripts/l5-rehearsal/accept-requests.ts), which gives
acceptance. Agreement with the stored figure is reported beside, never used to choose anything.

The stored specs and values come from a READ-ONLY local snapshot (psql with default_transaction_read_only); they and
the report are production-derived, so the report goes outside this repository (default
$QUOTIVA_REPORTS). No AI, no Modal, no database writes. SEC fetches: sequential, at most two a
second, the repository's identity, only the filings needed, within `--budget`.

  python -m kpi_extractor.evals.native_coverage --owner 12 --auto 6 --out "$QUOTIVA_REPORTS/coverage.json"
  python -m kpi_extractor.evals.native_coverage --companies owner:STZ,auto:NOW --out ...
"""
from __future__ import annotations

from .local_paths import reports_dir, sources_dir

import argparse
import hashlib
import json
import os
import re
import string
import subprocess
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from . import native_drive as drive

SOURCES = sources_dir()
REPORTS = reports_dir()
SNAPSHOT = ("-h", "127.0.0.1", "-p", "54329", "-U", "postgres", "-d", "quotiva_rehearsal")
SEED = "20261204"
RUN_ID = "3f7c0a2e-9b1d-4c5e-8a6f-1234567890ab"
_SAME = 10  # days: filings of one period

# The fixed sample rule: owner-built companies whose newest owner-decided quarter ended on or after 2026-08-01 and was
# filed (any form) in October-December 2026; automated companies with a processed 10-Q/10-K filed since 2026-10-01.
# Both ordered by md5(symbol || SEED).
OWNER_SAMPLE = f"""
with owner as (select company_id, symbol from business_kpi_specs where status = 'active' and model = 'owner'),
latest as (select v.company_id, max(v.period_end) pe from business_kpi_values v join owner o using (company_id)
            where v.owner_decision is not null and v.fiscal_period like 'Q%' group by 1),
f as (select f.company_id, string_agg(f.filed_at::text, ',') fs from business_kpi_filings f join latest l
         on l.company_id = f.company_id and abs(f.period_end - l.pe) <= {_SAME} group by 1)
select o.symbol from owner o join latest l using (company_id) join f using (company_id)
 where l.pe >= '2026-08-01' and f.fs ~ '2026-1[012]' order by md5(o.symbol || '{SEED}')"""
AUTO_SAMPLE = f"""
with auto as (select company_id, symbol from business_kpi_specs where status = 'active' and model is distinct from 'owner')
select a.symbol from auto a where exists (select 1 from business_kpi_filings f where f.company_id = a.company_id
   and f.document_role = 'periodic_report' and f.form in ('10-Q', '10-K') and f.status = 'processed'
   and f.filed_at >= '2026-10-01') order by md5(a.symbol || '{SEED}')"""


# --- the snapshot (read-only) ------------------------------------------------------------------------------------------

class Snapshot:
    def __init__(self, args: tuple[str, ...] = SNAPSHOT, psql: str = "psql"):
        self.args, self.psql = args, psql

    def rows(self, sql: str, *params: str) -> list[dict]:
        for value in params:  # literal parameters: quoted, never interpolated raw
            sql = sql.replace("%s", "'" + str(value).replace("'", "''") + "'", 1)
        env = {**os.environ, "PGOPTIONS": "-c default_transaction_read_only=on", "LC_ALL": "en_US.UTF-8"}
        out = subprocess.run([self.psql, *self.args, "-X", "-At", "-v", "ON_ERROR_STOP=1", "-c",
                              f"select coalesce(json_agg(t), '[]') from ({sql}) t"], capture_output=True, text=True,
                             env=env, check=True)
        return json.loads(out.stdout)

    def company(self, symbol: str) -> dict:
        (row,) = self.rows("select s.company_id, s.symbol, s.model, s.version, s.sources, s.names, s.groups, c.cik, "
                           "c.fiscal_year_end from business_kpi_specs s join companies c using (company_id) "
                           "where s.status = 'active' and s.symbol = %s", symbol)
        row["values"] = self.rows("select * from business_kpi_values where company_id = %s", row["company_id"])
        row["filings"] = self.rows("select * from business_kpi_filings where company_id = %s", row["company_id"])
        return row


# --- paced SEC fetches -------------------------------------------------------------------------------------------------

class Fetcher:
    """SEC documents into the shared cache (<cik>/<accession>/<file>, MANIFEST.jsonl), at most two a second."""

    def __init__(self, root: Path = SOURCES, budget: int = 120):
        self.root, self.budget, self.fetched, self.cached, self._last = root, budget, 0, 0, 0.0

    def path(self, url: str) -> Path:
        match = re.search(r"/edgar/data/(\d+)/(\d{18})/([^/?#]+)$", url)
        if not match:
            raise ValueError(f"not an EDGAR document URL: {url}")
        accession = f"{match[2][:10]}-{match[2][10:12]}-{match[2][12:]}"
        return self.root / match[1] / accession / match[3]

    def get(self, url: str) -> bytes | None:
        path = self.path(url)
        if path.exists():
            self.cached += 1
            return path.read_bytes()
        if self.fetched >= self.budget:
            return None
        import httpx
        time.sleep(max(0.0, 0.55 - (time.time() - self._last)))
        agent = os.environ.get("SEC_USER_AGENT", "TradeTracker admin@inferentica.com")
        response = httpx.get(url, headers={"User-Agent": agent}, timeout=120, follow_redirects=True)
        self._last, self.fetched = time.time(), self.fetched + 1
        if response.status_code != 200:
            return None
        data = response.content
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        with (self.root / "MANIFEST.jsonl").open("a") as manifest:
            manifest.write(json.dumps({"url": url, "path": str(path), "sha256": hashlib.sha256(data).hexdigest(),
                                       "bytes": len(data), "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}) + "\n")
        return data


def submission_url(cik: str, accession: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{accession}.txt"


# --- filings as refs ---------------------------------------------------------------------------------------------------

def _day(value) -> date | None:
    return date.fromisoformat(str(value)[:10]) if value else None


def _prefix_order(values: list[dict], url: str) -> str:
    """The exhibit's letter in the run that stored these rows ("A_T3" -> "A"), where a locator names one."""
    letters = [m[1] for v in values if v.get("source_url") == url
               for m in [re.match(r"^([A-Z])_", str((v.get("locator") or {}).get("table") or (v.get("locator") or {}).get("block") or ""))] if m]
    return min(letters) if letters else "~"


def _in_exhibit_order(urls: list[str], values: list[dict]) -> list[str]:
    """Each URL at the letter its stored rows name ("B_T3": the second exhibit); the others fill the free places in turn."""
    placed = {}
    for url in urls:
        letter = _prefix_order(values, url)
        if letter != "~" and letter not in placed:
            placed[letter] = url
    rest = iter(url for url in urls if url not in placed.values())
    ordered = []
    for letter in string.ascii_uppercase[:len(urls)]:
        ordered.append(placed.get(letter) or next(rest, None))
    return [url for url in ordered if url] + list(rest)


def filing_refs(company: dict, filings: list[dict]) -> tuple[list, list]:
    """(reports, releases) as FilingRefs; a release's exhibits are its stored URLs (the filing's first)."""
    from ..sources.base import FilingRef
    from ..sources.sec import release_period
    reports, releases = [], []
    for filing in sorted(filings, key=lambda f: f["filed_at"]):
        filed, url = _day(filing["filed_at"]), filing["source_url"]
        if filing["document_role"] == "periodic_report":
            reports.append(FilingRef(filing["accession"], filing["form"], filed, "periodic_report", url,
                                     period_end=_day(filing["period_end"])))
            continue
        urls = list(dict.fromkeys([url, *sorted({v["source_url"] for v in company["values"]
                                                  if v.get("source_accession") == filing["accession"] and v.get("source_url")})]))
        urls = _in_exhibit_order([u for u in urls if u], company["values"])
        exhibits = [SimpleNamespace(document=u.rsplit("/", 1)[1], document_type=None, url=u, description="") for u in urls if u]
        end = _day(filing["period_end"]) or release_period(filed, company["fiscal_year_end"] or "1231")
        releases.append(FilingRef(filing["accession"], filing["form"], filed, "earnings_release", url, period_end=end,
                                  exhibits=exhibits))
    return reports, releases


def _source(fetcher: Fetcher, company: dict, reports: list, releases: list, notes: list[str]) -> drive.LocalSource:
    source = drive.LocalSource()
    for ref in reports:
        for url, into in ((ref.source_url, source.documents), (submission_url(company["cik"], ref.accession), source.submissions)):
            data = fetcher.get(url)
            if data is None:
                notes.append(f"not fetched: {url}")
            else:
                into[url if into is source.documents else ref.accession] = data
    for ref in releases:
        for exhibit in ref.exhibits:
            data = fetcher.get(exhibit.url)
            if data is None:
                notes.append(f"not fetched: {exhibit.url}")
            else:
                source.documents[exhibit.url] = data
    return source


def _offset(company: dict, reports: list) -> int:
    """The company's fiscal-year naming, from its stored filings' own labels (as the run learns it from XBRL)."""
    from ..domain.fiscal import fiscal_label
    for filing in company["filings"]:
        if filing.get("fiscal_year") and filing.get("period_end") and filing["fiscal_period"] in ("Q1", "Q2", "Q3", "Q4", "FY"):
            for offset in (0, 1, -1):
                try:
                    year, _ = fiscal_label(_day(filing["period_end"]), company["fiscal_year_end"] or "1231",
                                           annual=filing["fiscal_period"] == "FY", year_offset=offset)
                except Exception:  # noqa: BLE001 - a label that fits no calendar: try the next filing
                    break
                if year == str(filing["fiscal_year"]):
                    return offset
    return 0


# --- counting ----------------------------------------------------------------------------------------------------------

def _why_partial(payload: dict) -> str:
    if payload.get("kind") == "derivation":
        return "derivation inputs not served"
    if not payload.get("document_ref"):
        return "no registered bytes (none captured, or they do not decode to the text read)"
    return "the locator did not reopen to the printed text"


def _key(row: dict) -> tuple:
    return row["group_key"], row["kpi_key"], str(row["fiscal_year"]), row["fiscal_period"]


def summarize(outcomes: list[dict], evidenced: list, written: dict[str, float], truth: dict[str, float]) -> dict:
    """The publish step's per-path summary (`coverage_summary`: readings, evidence complete, reopened, request built,
    decisions, reasons), with why evidence stayed partial and, beside it, agreement with the stored figure."""
    from ..steps.publish import coverage_summary, slot_name
    summary = coverage_summary(outcomes)
    partial = {slot_name(r.row): _why_partial(r.evidence[0].payload()) for r in evidenced
               if r.evidence and all(e.completeness != "reproducible" for e in r.evidence)}
    for item in outcomes:
        row = summary[item["path"]]
        if item["evidence"] == "partial" and item["slot"] in partial:
            reasons = row.setdefault("partial_why", {})
            reasons[partial[item["slot"]]] = reasons.get(partial[item["slot"]], 0) + 1
        if item["slot"] in written:
            agrees = truth.get(item["slot"]) is not None and float(truth[item["slot"]]) == float(written[item["slot"]])
            name = "agrees_with_stored" if agrees else "differs_or_not_stored"
            row[name] = row.get(name, 0) + 1
    return summary


def request_records(lane: str, symbol: str, company_id: str, results: list[dict]) -> list[dict]:
    """Every request the step built, with each observation's extraction path (by slot), for the backend replay."""
    from ..steps.publish import slot_name
    records = []
    for result in results:
        if not result.get("request"):
            continue
        paths = {o["slot"] + ("#supporting" if o.get("role") == "supporting" else ""): o["path"]
                 for o in result.get("outcomes") or [] if o.get("in_request")}
        records.append({"lane": lane, "symbol": symbol, "company_id": company_id, "filing": result["filing"],
                        "status_here": result["status"], "paths": paths, "request": result["request"]})
    for record in records:
        for observation in record["request"].get("observations", []):
            slot = slot_name(observation) + ("#supporting" if observation.get("role") == "supporting" else "")
            observation_path = record["paths"].get(slot)
            record.setdefault("observation_paths", {})[observation["ref"]] = observation_path
    return records


def _filing_results(results: list[dict]) -> list[dict]:
    return [{"filing": r["filing"], "status": r["status"], "reason": r.get("reason"),
             "observations": len((r.get("request") or {}).get("observations", [])),
             "evidence_added": len((r.get("request") or {}).get("evidence", [])),
             "documents": len((r.get("request") or {}).get("source_documents", []))} for r in results]


# --- the two lanes -----------------------------------------------------------------------------------------------------

def owner_case(snapshot: Snapshot, fetcher: Fetcher, symbol: str) -> dict:
    from ..owner.refresh import OwnerRefresh
    from ..steps.publish import EvidencedReading, path_of, slot_name
    from ..steps.publish_derived import owner_derived
    company = snapshot.company(symbol)
    decided = [v for v in company["values"] if v.get("owner_decision") and v["fiscal_period"].startswith("Q")]
    end = max(_day(v["period_end"]) for v in decided)
    within = lambda day: day is not None and abs((day - end).days) <= _SAME  # noqa: E731
    target = [f for f in company["filings"] if within(_day(f["period_end"]))
              or (f["period_end"] is None and f["document_role"] == "earnings_release" and _day(f["filed_at"]) > end)]
    before_values = [v for v in company["values"] if not within(_day(v["period_end"]))]
    before_filings = {f["accession"]: f for f in company["filings"] if f not in target}
    reports, releases = filing_refs(company, target)
    notes: list[str] = []
    source = _source(fetcher, company, reports, releases, notes)
    control = drive.RecordingControl(company["company_id"], company["cik"], RUN_ID)
    spec = {"model": "owner", "version": company["version"], "sources": company["sources"], "names": company["names"],
            "groups": company["groups"]}
    with drive.publication_on():
        pipeline = drive.pipeline_for(source, control, symbol=symbol, company_id=company["company_id"], cik=company["cik"],
                                      fiscal_year_end=company["fiscal_year_end"] or "1231",
                                      offset=_offset(company, reports), values=before_values, filings=company["filings"])
        try:
            refresh = OwnerRefresh(symbol, spec, before_values, before_filings, facts=pipeline._owner_facts,
                                   document=pipeline._owner_document, capture=pipeline._owner_captured)
            plan = refresh.plan(reports, releases)
            pipeline.store.write(plan.rows)
            pipeline.evidenced = [EvidencedReading(row, (evidence,), documents=(doc.payload(),) if doc else (),
                                                   path=path_of(row, True)) for row, evidence, doc in refresh.evidenced(plan)]
            results = pipeline._publish_l5(owner_derived([row for row in plan.rows if row["method"] == "derived"],
                                                         refresh.derived_inputs(plan)), owner=True, written=plan.rows)
            outcomes = list(pipeline.l5_outcomes)
        finally:
            pipeline._prefetch.shutdown(wait=True)
    truth = {slot_name(v): v["value"] for v in company["values"] if within(_day(v["period_end"]))}
    written = {slot_name(row): row["value"] for row in plan.rows}
    return {"lane": "owner", "symbol": symbol, "company_id": company["company_id"], "period_end": end.isoformat(),
            "filings": [f"{r.form} {r.role} {r.filed}" for r in [*reports, *releases]],
            "rows": len(plan.rows), "hand": Counter(h.kind for h in plan.hand), "stored_rows_in_period": len(truth),
            "paths": summarize(outcomes, pipeline.evidenced, written, truth), "results": _filing_results(results),
            "outcomes": outcomes, "requests": request_records("owner", symbol, company["company_id"], results),
            "notes": notes + plan.log[:20]}


def automated_case(snapshot: Snapshot, fetcher: Fetcher, symbol: str) -> dict:
    from ..steps.publish import slot_name
    company = snapshot.company(symbol)
    reports = [f for f in company["filings"] if f["document_role"] == "periodic_report" and f["form"] in ("10-Q", "10-K")
               and f["status"] == "processed" and str(f["filed_at"]) >= "2026-10-01"]
    report = max(reports, key=lambda f: f["filed_at"])
    cells = [v for v in company["values"] if v["validation_status"] == "verified" and str(v.get("filed_at") or "") >= "2026-10-01"
             and isinstance((v.get("locator") or {}).get("row"), int) and isinstance((v.get("locator") or {}).get("col"), int)]
    release_accession = max((v["source_accession"] for v in cells), key=lambda a: max(str(v["filed_at"]) for v in cells
                                                                                      if v["source_accession"] == a), default=None)
    release = [f for f in company["filings"] if f["accession"] == release_accession]
    cell_rows = [v for v in cells if v["source_accession"] == release_accession]
    report_refs, _ = filing_refs(company, [report])
    _, release_refs = filing_refs(company, release)
    notes: list[str] = []
    source = _source(fetcher, company, report_refs, release_refs, notes)
    control = drive.RecordingControl(company["company_id"], company["cik"], RUN_ID)
    held = {_key(v) for v in cell_rows} | {_key(v) for v in company["values"] if v.get("source_accession") == report["accession"]}
    with drive.publication_on():
        pipeline = drive.pipeline_for(source, control, symbol=symbol, company_id=company["company_id"], cik=company["cik"],
                                      fiscal_year_end=company["fiscal_year_end"] or "1231",
                                      offset=_offset(company, report_refs),
                                      values=[v for v in company["values"] if _key(v) not in held], filings=company["filings"])
        try:
            reading = drive.read_report(pipeline, report_refs[0]) if report_refs[0].accession in source.submissions else None
            records = list(reading.records) if reading is not None else []
            ready = [ref for ref in release_refs if all(e.url in source.documents for e in ref.exhibits)]
            letters = {m[1] for v in cell_rows if (m := re.match(r"^([A-Z])_", str(v["locator"]["table"])))}
            if ready and letters and max(letters) > string.ascii_uppercase[len(ready[0].exhibits) - 1]:
                notes.append(f"cell rows name exhibit {max(letters)} but {len(ready[0].exhibits)} exhibits are known")
            if ready:
                drive.read_cells(pipeline, ready[0], ready[0].exhibits, [{**v, "value": float(v["value"])} for v in cell_rows])
            results = drive.publish(pipeline)
            outcomes = list(pipeline.l5_outcomes)
        finally:
            pipeline._prefetch.shutdown(wait=True)
    truth = {slot_name(v): v["value"] for v in company["values"]}
    written = {slot_name(row): row["value"] for row in records + [dict(v) for v in pipeline.values.values()
                                                                  if _key(v) in {_key(c) for c in cell_rows}]}
    return {"lane": "automated", "symbol": symbol, "company_id": company["company_id"],
            "report": f"{report['form']} {report['filed_at']}", "release": release[0]["filed_at"] if release else None,
            "report_reading": [reading.status, *reading.notes] if reading is not None else None,
            "report_records": len(records), "cell_rows": len(cell_rows),
            "paths": summarize(outcomes, pipeline.evidenced, written, truth), "results": _filing_results(results),
            "outcomes": outcomes, "requests": request_records("auto", symbol, company["company_id"], results), "notes": notes}


# --- the run -----------------------------------------------------------------------------------------------------------

def _merge(totals: dict, paths: dict) -> None:
    for path, row in paths.items():
        into = totals.setdefault(path, {})
        for name, value in row.items():
            if isinstance(value, dict):
                bucket = into.setdefault(name, {})
                for key, count in value.items():
                    bucket[key] = bucket.get(key, 0) + count
            else:
                into[name] = into.get(name, 0) + value


def run(companies: list[tuple[str, str]], snapshot: Snapshot, fetcher: Fetcher, log=print,
        requests_out: Path | None = None) -> dict:
    cases, totals = [], {}
    for lane, symbol in companies:
        started = time.time()
        try:
            case = owner_case(snapshot, fetcher, symbol) if lane == "owner" else automated_case(snapshot, fetcher, symbol)
        except Exception as error:  # noqa: BLE001 - one company's failure is reported, the rest still run
            case = {"lane": lane, "symbol": symbol, "error": f"{type(error).__name__}: {error}"[:500]}
        case["seconds"] = round(time.time() - started, 1)
        log(f"{lane} {symbol}: {case.get('error') or {p: r['decisions'] for p, r in case['paths'].items()}}")
        _merge(totals, case.get("paths") or {})
        if requests_out is not None:
            requests_out.mkdir(parents=True, exist_ok=True)
            for record in case.get("requests") or []:
                (requests_out / f"{lane}_{symbol}_{record['filing'] or 'none'}.json").write_text(
                    json.dumps(record, indent=2, default=str) + "\n")
        case["requests"] = [{k: v for k, v in r.items() if k != "request"} for r in case.get("requests") or []]
        cases.append(case)
    return {"sample_rule": {"owner": " ".join(OWNER_SAMPLE.split()), "automated": " ".join(AUTO_SAMPLE.split()), "seed": SEED},
            "companies": [f"{lane}:{symbol}" for lane, symbol in companies], "fetches": {"fetched": fetcher.fetched,
            "cached": fetcher.cached, "budget": fetcher.budget}, "totals": dict(sorted(totals.items())), "cases": cases}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Native-evidence coverage replay (offline, read-only snapshot)")
    parser.add_argument("--companies", help="lane:SYMBOL,... (lane owner or auto); default: the sample rule")
    parser.add_argument("--owner", type=int, default=12)
    parser.add_argument("--auto", type=int, default=6)
    parser.add_argument("--budget", type=int, default=120, help="most SEC requests this run may make")
    parser.add_argument("--out", type=Path, default=REPORTS / "coverage.json")
    parser.add_argument("--requests-out", type=Path, help="a folder for every built request (one file per company and "
                        "filing; production-derived: keep it outside the repository)")
    args = parser.parse_args(argv)
    snapshot, fetcher = Snapshot(), Fetcher(budget=args.budget)
    if args.companies:
        companies = [("owner" if lane == "owner" else "auto", symbol) for lane, symbol in
                     (item.split(":", 1) for item in args.companies.split(","))]
    else:
        companies = ([("owner", r["symbol"]) for r in snapshot.rows(OWNER_SAMPLE)[:args.owner]]
                     + [("auto", r["symbol"]) for r in snapshot.rows(AUTO_SAMPLE)[:args.auto]])
    report = run(companies, snapshot, fetcher, requests_out=args.requests_out)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, default=str) + "\n")
    print(json.dumps(report["totals"], indent=1))
    print(f"report: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
