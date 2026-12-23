"""Backfills the SEC filing archive for owner-built companies. Their filings were read by hand, outside the pipeline, so
many were never archived. For every filing a company's figures cite, this reports the parts the archive lacks and, with
--write, downloads each such filing once and stores them in the layout the pipeline reads (sources/archive.py). A part
already there is never written again, so a run can be stopped and started over. No AI, nothing stored in the database.

    python -m kpi_extractor.ops.archive_backfill                           # report only: no filing is downloaded
    python -m kpi_extractor.ops.archive_backfill --write --symbols A,TSM   # archive what these companies lack

It runs in the Evaluate workflow, whose "eval" runs take no company lock and store nothing.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from edgar import Company
from edgar.entity.submissions import create_entity_from_submissions_json
from edgar.settings import get_identity
from edgar.sgml.sgml_parser import SECHTMLResponseError

from .cli import normalize_symbols
from .control import ControlError, ControlPlane
from ..sources import sec
from ..sources.archive import Archive, exhibits_record, filing_folder, xbrl_parts
from ..sources.shared_sec import SharedSecError, require_direct_sec_allowed, shared_sec_client_from_env

XBRL, EXHIBITS = "xbrl.json", "exhibits-2.json"
_REPORT_FORMS = {"10-Q", "10-K", "10-KT", "10-QT", "20-F", "40-F"}
# The control plane fails a run left 45 minutes without an update, and archiving updates nothing: each run is finished
# after 20 minutes and the next started. A run names only the companies about to be read (the console shows them as
# being read while it is open).
RUN_SECONDS = 20 * 60
RUN_COMPANIES = 10
GROUP = 20  # filings between two looks at the clock
THREADS = 4
# SEC allows 10 requests a second. edgartools' own requests (filing lists, a rare index page) are held to 3 by
# EDGAR_RATE_LIMIT_PER_SEC and submission downloads to 2 here, so both together stay at 5.
SUBMISSIONS_PER_SECOND = 2
EDGARTOOLS_PER_SECOND = 3
# This many failures in a row is SEC or the archive refusing everything, not filings at fault.
GIVE_UP_AFTER = 15
_CIK_IN_URL = re.compile(r"/edgar/data/(\d+)/")


def required_parts(form: str) -> tuple[str, ...]:
    """What the archive keeps of a filing. A 6-K can be a quarterly report with XBRL or a release, so it gets both
    (an empty XBRL marker when it has none, as the pipeline writes). A prospectus keeps its documents."""
    base = form.upper().removesuffix("/A")
    if base in _REPORT_FORMS:
        return (XBRL,)
    return (EXHIBITS, XBRL) if base == "6-K" else (EXHIBITS,)


class Pacer:
    """At most `rate` turns a second across threads."""

    def __init__(self, rate: float, clock=time.monotonic, sleep=time.sleep):
        self.step, self.clock, self.sleep = 1 / rate, clock, sleep
        self._next, self._lock = 0.0, threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = self.clock()
            turn = max(now, self._next)
            self._next = turn + self.step
        if turn > now:
            self.sleep(turn - now)


class Runs:
    """The control plane, in short eval runs: each is finished before the plane would fail it for standing still."""

    def __init__(self, plane: ControlPlane, clock=time.monotonic):
        self.plane, self.clock = plane, clock
        self.symbols: set[str] = set()
        self.started = 0.0
        self.bytes_sent = 0
        self._lock = threading.Lock()

    def start(self, symbols: list[str]) -> list[str]:
        self.close()
        reply = self.plane.call("start", runId=None, triggerType="eval", symbols=symbols, quarters=1, forceRefresh=False)
        self.plane.run_id = reply["runId"]
        self.symbols, self.started = set(reply.get("symbols") or []), self.clock()
        return list(reply.get("symbols") or [])

    def ensure(self, symbol: str, upcoming: list[str]) -> None:
        """An open run that names the company and is young enough; else a new one for it and the next ones."""
        if self.plane.run_id and symbol in self.symbols and self.clock() - self.started < RUN_SECONDS:
            return
        self.start(upcoming[:RUN_COMPANIES])

    def close(self) -> None:
        if not self.plane.run_id:
            return
        try:
            self.plane.call("finish", summary={"companies": 0, "archiveBackfill": True})
        except ControlError as error:  # the plane's own recovery closes it
            print(f"Run {self.plane.run_id} not finished: {_safe(error)}", flush=True)
        self.plane.run_id = None

    def call(self, operation: str, **payload) -> dict:
        if operation == "archive_put":
            with self._lock:
                self.bytes_sent += sum(file["size"] for file in payload.get("files") or [])
        return self.plane.call(operation, **payload)


def _safe(error: object) -> str:
    """An error fit for a public log: the archive's links carry signatures in their query strings."""
    return re.sub(r"\?\S+", "?…", f"{type(error).__name__}: {error}")[:300]


def hold_submission(filing, pacer: Pacer, archive=None, cik: int | None = None) -> None:
    """Holds a filing's full submission: the archive's raw copy, else Quotiva's shared SEC acquisition service when
    configured, else SEC's (unless direct SEC is disabled), read past edgartools' cache (which keeps every download for
    good and would fill the runner's disk). An answer that does not name the filing is an error page and is asked again:
    nothing is ever archived from it. `cik` is the filer the filing was listed under; shared acquisition is addressed
    by it, so without it the filing's own `cik` is used, and a filing that names neither is an error, not a crash."""
    if archive is not None and (text := archive.read_submission(filing.accession_no)):
        try:
            sec._hold_submission(filing, text)
            return
        except Exception:  # noqa: BLE001 - a damaged copy: shared SEC or EDGAR then
            pass
    if client := shared_sec_client_from_env():
        filer = cik if cik is not None else getattr(filing, "cik", None)
        if filer is None:
            raise SharedSecError(f"Shared SEC acquisition of {filing.accession_no} needs the filer's CIK; none was given")
        text = client.fetch_submission_text(int(filer), filing.accession_no)
        if filing.accession_no not in text[:5_000]:
            raise SECHTMLResponseError(f"Shared SEC answered no submission for {filing.accession_no}")
        sec._hold_submission(filing, text)
        return
    require_direct_sec_allowed("archive_backfill.hold_submission")

    def download() -> None:
        pacer.wait()
        response = httpx.get(filing.text_url, headers={"User-Agent": get_identity()}, timeout=180,
                             follow_redirects=True)
        response.raise_for_status()
        if filing.accession_no not in response.text[:5_000]:
            raise SECHTMLResponseError(f"SEC answered no submission for {filing.accession_no}")
        sec._hold_submission(filing, response.text)

    sec._with_retries(download)


def archive_parts(filing, parts: list[str], archive: Archive) -> dict:
    """Writes a filing's missing parts from the submission it holds. Says what is stored but empty."""
    folder = filing_folder(filing.filing_date, filing.form, filing.accession_no)
    notes: dict = {}
    if EXHIBITS in parts:
        base = filing.form.upper().removesuffix("/A")
        if base in ("8-K", "6-K"):
            documents = sec._archived_exhibits(filing, archive)
        else:  # a prospectus or registration statement: its own document and its exhibits 99
            documents = [item for item in filing.attachments if item.is_html() and (
                str(item.document_type or "").upper() in (filing.form.upper(), base)
                or str(item.document_type or "").upper().startswith("EX-99"))]
            if not documents:
                raise ValueError("no document found in the submission")
            archive.write_json(folder, EXHIBITS, exhibits_record(documents, sec._MAX_EXHIBIT_BYTES))
        if empty := [item.document for item in documents if sec.exhibit_html(item) is None]:
            notes["empty_exhibits"] = empty
    if XBRL in parts:
        data = xbrl_parts(filing)
        if data is None:
            notes["no_xbrl"] = True
        archive.write_json(folder, XBRL, data or sec._NO_XBRL)
    if lost := [part for part in parts if not archive.has(folder, part)]:
        raise ControlError(f"not stored: {', '.join(lost)}")
    return notes


def edgar_filings(cik: int) -> tuple[str, dict]:
    """A filer's name and every filing it has on SEC, by accession. Uses Quotiva's shared SEC service when configured,
    else asks SEC directly (unless direct SEC is disabled)."""
    if client := shared_sec_client_from_env():
        listing = client.fetch_submissions_json(cik)
        company = create_entity_from_submissions_json(listing, entity_type="company")
        return str(company.name), {filing.accession_no: filing for filing in company.get_filings()}
    require_direct_sec_allowed("archive_backfill.edgar_filings")

    def read():
        company = Company(cik)
        return str(company.name), {filing.accession_no: filing for filing in company.get_filings()}
    return sec._with_retries(read)


class Backfill:
    def __init__(self, runs: Runs, write: bool, deadline: float, list_filings=edgar_filings, clock=time.monotonic):
        self.runs, self.write, self.deadline = runs, write, deadline
        self.list_filings, self.clock = list_filings, clock
        self.pacer = Pacer(SUBMISSIONS_PER_SECOND)
        self.failures_in_a_row = 0
        self._filers: dict[int, tuple[str, dict]] = {}

    def out_of_time(self) -> bool:
        return self.clock() >= self.deadline

    def gave_up(self) -> bool:
        return self.failures_in_a_row >= GIVE_UP_AFTER

    def _archive(self, symbol: str, cik: int) -> Archive:
        archive = Archive(self.runs, symbol, cik, log=lambda line: print(_safe_line(line), flush=True))
        archive._listing()
        if archive._refused:  # an unlisted archive would count every filing as missing
            raise ControlError(f"archive of CIK {cik} could not be listed")
        return archive

    def resolve(self, cited: dict[str, str | None], registry: int | None) -> tuple[dict, list[str]]:
        """Each cited filing as SEC lists it, with the filer it is archived under: the one its stored address names
        (an earlier filer's filings sit under its own ID, as in the pipeline), else the company's."""
        named = {accession: int(match.group(1)) for accession, url in cited.items()
                 if (match := _CIK_IN_URL.search(url or ""))}
        others = [cik for cik in dict.fromkeys([registry, *named.values()]) if cik]
        found, unresolved = {}, []
        for accession in sorted(cited):
            for cik in dict.fromkeys([cik for cik in [named.get(accession), *others] if cik]):
                if cik not in self._filers:
                    self._filers[cik] = self.list_filings(cik)
                if filing := self._filers[cik][1].get(accession):
                    found[accession] = (cik, filing)
                    break
            else:
                unresolved.append(accession)
        return found, unresolved

    def lacking(self, symbol: str, found: dict) -> dict[str, list[str]]:
        """The required parts each filing lacks, from a fresh listing of the archive."""
        archives = {cik: self._archive(symbol, cik) for cik in {cik for cik, _ in found.values()}}
        lacking = {}
        for accession, (cik, filing) in found.items():
            folder = filing_folder(filing.filing_date, filing.form, accession)
            if parts := [part for part in required_parts(filing.form) if not archives[cik].has(folder, part)]:
                lacking[accession] = parts
        return lacking

    def company(self, symbol: str, upcoming: list[str]) -> dict | None:
        """One company's result; None when it is not owner-built."""
        self.runs.ensure(symbol, upcoming)
        state = self.runs.call("symbol_state", symbol=symbol)
        if (state.get("spec") or {}).get("model") != "owner":
            return None
        cited = {row["accession"]: row.get("source_url") for row in state.get("filings") or []}
        self._filers = {}  # one company's filing lists at a time
        found, unresolved = self.resolve(cited, int(state["cik"]) if state.get("cik") else None)
        lacking = self.lacking(symbol, found)
        result = {"symbol": symbol, "cited": len(cited), "lacking_before": len(lacking), "unresolved": unresolved,
                  "archived": 0, "errors": {}, "empty_exhibits": {}, "no_xbrl": []}
        if self.write and lacking:
            self._label(symbol, {found[accession][0] for accession in lacking})
            left = lacking
            for _attempt in (1, 2):  # once more for what failed, against a fresh listing
                self._write(symbol, upcoming, found, left, result)
                self.runs.ensure(symbol, upcoming)
                left = self.lacking(symbol, found)
                if not left or self.out_of_time() or self.gave_up():
                    break
            lacking = left
            result["errors"] = {key: value for key, value in result["errors"].items() if key in lacking}
        result["missing"] = [{"accession": accession, "form": found[accession][1].form,
                              "filed": str(found[accession][1].filing_date), "parts": parts}
                             for accession, parts in sorted(lacking.items())]
        return result

    def _label(self, symbol: str, ciks: set[int]) -> None:
        for cik in sorted(ciks):
            self._archive(symbol, cik).label(symbol, self._filers[cik][0])

    def _write(self, symbol: str, upcoming: list[str], found: dict, lacking: dict, result: dict) -> None:
        todo = sorted(lacking)
        with ThreadPoolExecutor(max_workers=THREADS) as pool:
            for start in range(0, len(todo), GROUP):
                if self.out_of_time() or self.gave_up():
                    return
                self.runs.ensure(symbol, upcoming)
                group = todo[start:start + GROUP]
                # A new listing each group: an Archive that was refused one write stops writing.
                archives = {cik: self._archive(symbol, cik) for cik in {found[accession][0] for accession in group}}

                def one(accession: str):
                    cik, filing = found[accession]
                    try:
                        hold_submission(filing, self.pacer, archives[cik], cik)
                        return accession, archive_parts(filing, lacking[accession], archives[cik]), None
                    except Exception as error:  # noqa: BLE001 - reported; the next pass tries again
                        return accession, {}, _safe(error)
                    finally:
                        filing._sgml = None  # submissions run to 100 MB each

                for accession, notes, error in pool.map(one, group):
                    if error:
                        self.failures_in_a_row += 1
                        result["errors"][accession] = error
                        print(f"{symbol} {accession}: {error}", flush=True)
                        continue
                    self.failures_in_a_row = 0
                    result["archived"] += 1
                    if notes.get("no_xbrl"):
                        result["no_xbrl"].append(accession)
                    if notes.get("empty_exhibits"):
                        result["empty_exhibits"][accession] = notes["empty_exhibits"]


def _safe_line(line: str) -> str:
    return re.sub(r"\?\S+", "?…", line)


def totals(companies: list[dict], failed: dict, unreached: list[str], bytes_sent: int) -> dict:
    return {
        "owner_companies": len(companies) + len(failed),
        "cited": sum(row["cited"] for row in companies),
        "lacking_before": sum(row["lacking_before"] for row in companies),
        "archived": sum(row["archived"] for row in companies),
        "missing": sum(len(row["missing"]) for row in companies),
        "unresolved": sum(len(row["unresolved"]) for row in companies),
        "no_xbrl_written": sum(len(row["no_xbrl"]) for row in companies),
        "filings_with_empty_exhibits": sum(len(row["empty_exhibits"]) for row in companies),
        "failed_companies": len(failed),
        "not_reached": len(unreached),
        "bytes_sent": bytes_sent,
    }


def complete(summary: dict) -> bool:
    """Every cited filing of every company asked for is in the archive."""
    return not any(summary[key] for key in ("missing", "unresolved", "failed_companies", "not_reached"))


def backfill(job: Backfill, symbols: list[str], save, log=print) -> dict:
    companies, failed, unreached = [], {}, []
    for index, symbol in enumerate(symbols):
        if job.out_of_time() or job.gave_up():
            unreached = symbols[index:]
            break
        try:
            row = job.company(symbol, symbols[index:])
        except Exception as error:  # noqa: BLE001 - the other companies carry on
            failed[symbol] = _safe(error)
            job.failures_in_a_row += 1
            log(f"{symbol}: {failed[symbol]}")
            continue
        if row is None:
            continue
        companies.append(row)
        log(f"{symbol}: {row['cited']} cited, {row['lacking_before']} lacked, {row['archived']} archived, "
            f"{len(row['missing'])} missing, {len(row['unresolved'])} unresolved")
        save({"totals": totals(companies, failed, symbols[index + 1:], job.runs.bytes_sent),
              "companies": companies, "failed": failed, "not_reached": symbols[index + 1:]})
    report = {"totals": totals(companies, failed, unreached, job.runs.bytes_sent), "companies": companies,
              "failed": failed, "not_reached": unreached}
    save(report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols", default="", help="Comma-separated tickers; every owner-built company when empty")
    parser.add_argument("--write", action="store_true", help="Archive what is missing (otherwise only report it)")
    parser.add_argument("--max-minutes", type=int, default=320, help="Stop cleanly before the job's own time limit")
    parser.add_argument("--out", default="eval-results/archive-backfill.json")
    args = parser.parse_args(argv)
    os.environ["EDGAR_RATE_LIMIT_PER_SEC"] = str(EDGARTOOLS_PER_SECOND)  # before edgartools makes its first request
    sec.configure_identity()
    started = time.monotonic()
    runs = Runs(ControlPlane(os.environ["BUSINESS_KPI_WORKFLOW_URL"]))
    symbols = normalize_symbols(args.symbols)
    if not symbols:  # a run with no symbols names every tracked company; closed at once
        symbols = sorted(normalize_symbols(runs.start([])))
        runs.close()
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    job = Backfill(runs, args.write, started + args.max_minutes * 60)
    try:
        report = backfill(job, symbols, lambda data: out.write_text(json.dumps(data, indent=1)),
                          log=lambda line: print(line, flush=True))
    finally:
        runs.close()
    summary = report["totals"]
    print(f"{'Archived' if args.write else 'Report'} in {(time.monotonic() - started) / 60:.0f} min: {summary}")
    if job.gave_up():
        print(f"Stopped after {GIVE_UP_AFTER} failures in a row")
    if args.write:
        return 0 if complete(summary) else 1
    return 1 if summary["failed_companies"] else 0


if __name__ == "__main__":
    sys.exit(main())
