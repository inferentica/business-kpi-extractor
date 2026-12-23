"""The archive backfill: what it counts as missing, what it writes, and that running it again writes nothing."""
from datetime import date

import pytest

from kpi_extractor.ops import archive_backfill as module
from kpi_extractor.ops.archive_backfill import EXHIBITS, XBRL, Backfill, Pacer, Runs, backfill, complete, required_parts
from kpi_extractor.sources import archive as archive_module
from kpi_extractor.sources.archive import filing_folder
from tests.sources.test_archive import Bucket

REPORT, RELEASE, OLD = "0000000001-26-000001", "0000000001-26-000002", "0000000002-18-000003"


class Exhibit:
    document, document_type, description, url = "ex99.htm", "EX-99.1", "Release", "https://www.sec.gov/x/ex99.htm"
    content = "<p>Revenue</p>"

    def is_html(self):
        return True


class Filing:
    def __init__(self, accession, form):
        self.accession_no, self.form, self.filing_date = accession, form, date(2026, 8, 1)
        self.attachments, self._sgml = [Exhibit()], None


class Plane(Bucket):
    """The control plane's runs and state on top of the archive."""

    def __init__(self, model="owner"):
        super().__init__()
        self.model, self.run_id, self.started, self.finished, self.refuse = model, None, [], 0, False

    def call(self, operation, **payload):
        if operation == "start":
            self.started.append(payload["symbols"])
            assert payload["triggerType"] == "eval"
            return {"runId": f"run-{len(self.started)}", "symbols": payload["symbols"]}
        if operation == "finish":
            self.finished += 1
            return {}
        if operation == "symbol_state":
            return {"spec": {"model": self.model}, "cik": 1, "filings": [
                {"accession": REPORT, "source_url": "https://www.sec.gov/Archives/edgar/data/1/a/r.htm"},
                {"accession": RELEASE, "source_url": ""},
                {"accession": OLD, "source_url": "https://www.sec.gov/Archives/edgar/data/2/b/r.htm"}]}
        if operation == "archive_list":
            reply = super().call(operation, **payload)
            prefix = f"filings/{payload['cik']}/"
            return {"files": {key: link for key, link in reply["files"].items() if key.startswith(prefix)}}
        if operation == "archive_put" and self.refuse:
            return {"uploads": {}}
        return super().call(operation, **payload)


LISTS = {1: ("Now Inc.", {REPORT: Filing(REPORT, "10-Q"), RELEASE: Filing(RELEASE, "8-K")}),
         2: ("Earlier Inc.", {OLD: Filing(OLD, "10-K")})}


@pytest.fixture
def plane(monkeypatch):
    plane = Plane()
    monkeypatch.setattr(archive_module.urllib.request, "urlopen", plane.urlopen)
    monkeypatch.setattr(module, "hold_submission", lambda filing, pacer, archive=None, cik=None: None)
    monkeypatch.setattr(module, "xbrl_parts", lambda filing: {"version": 1, "parts": {"instance": "<x/>"}})
    monkeypatch.setattr(module.sec, "_html_exhibits", lambda filing, archive=None: list(filing.attachments))
    return plane


def _job(plane, write):
    return Backfill(Runs(plane), write, float("inf"), list_filings=LISTS.__getitem__)


def _run(plane, write):
    return backfill(_job(plane, write), ["X"], lambda data: None, log=lambda *_: None)


def test_each_form_has_its_parts():
    assert required_parts("10-Q") == required_parts("10-K/A") == required_parts("20-F") == (XBRL,)
    assert required_parts("8-K/A") == required_parts("424B4") == required_parts("10-12B/A") == (EXHIBITS,)
    assert required_parts("6-K") == (EXHIBITS, XBRL)


def test_a_report_writes_nothing(plane):
    totals = _run(plane, write=False)["totals"]
    assert (totals["cited"], totals["lacking_before"], totals["missing"]) == (3, 3, 3)
    assert plane.objects == {} and "archive_put" not in plane.calls


def test_writing_fills_the_layout_and_running_again_writes_nothing(plane):
    first = _run(plane, write=True)["totals"]
    assert (first["archived"], first["missing"]) == (3, 0) and complete(first)
    day = date(2026, 8, 1)
    assert set(plane.objects) == {
        f"filings/1/{filing_folder(day, '10-Q', REPORT)}/xbrl.json.gz",
        f"filings/1/{filing_folder(day, '8-K', RELEASE)}/exhibits-2.json.gz",
        # An earlier filer's filing sits under its own ID, as the pipeline files it.
        f"filings/2/{filing_folder(day, '10-K', OLD)}/xbrl.json.gz",
        "filings/1/company.json", "filings/2/company.json"}
    writes = plane.calls.count("archive_put")
    again = _run(plane, write=True)["totals"]
    assert (again["lacking_before"], again["archived"]) == (0, 0) and plane.calls.count("archive_put") == writes
    assert first["bytes_sent"] > 0


def test_a_refused_write_stays_missing(plane):
    plane.refuse = True
    report = _run(plane, write=True)
    assert report["totals"]["missing"] == 3 and not complete(report["totals"])
    assert set(report["companies"][0]["errors"]) == {REPORT, RELEASE, OLD}


def test_an_archive_that_cannot_be_listed_fails_the_company_instead_of_counting_it_missing(plane, monkeypatch):
    original = plane.call

    def down(operation, **payload):
        if operation == "archive_list":
            raise module.ControlError("archive_list failed (500)")
        return original(operation, **payload)
    monkeypatch.setattr(plane, "call", down)
    report = _run(plane, write=False)
    assert report["companies"] == [] and list(report["failed"]) == ["X"]


def test_ai_built_companies_are_left_alone(plane):
    plane.model = "deepseek"
    assert _run(plane, write=True)["companies"] == [] and plane.objects == {}


def test_a_filing_sec_does_not_list_is_unresolved(plane):
    job = Backfill(Runs(plane), False, float("inf"), list_filings=lambda cik: ("Now Inc.", {}))
    totals = backfill(job, ["X"], lambda data: None, log=lambda *_: None)["totals"]
    assert totals["unresolved"] == 3 and not complete(totals)


def test_a_run_is_replaced_before_it_would_be_failed_as_stalled(plane):
    now = [0.0]
    runs = Runs(plane, clock=lambda: now[0])
    runs.ensure("A", ["A", "B"])
    runs.ensure("B", ["B"])
    assert len(plane.started) == 1
    now[0] = module.RUN_SECONDS
    runs.ensure("B", ["B"])
    assert plane.started == [["A", "B"], ["B"]] and plane.finished == 1


def test_nothing_is_archived_from_an_answer_that_is_not_the_filing(monkeypatch):
    monkeypatch.setattr(module.sec, "_SEC_WAITS", ())
    monkeypatch.setattr(module, "get_identity", lambda: "Tests tests@example.test")

    class Page:
        text = "<html>Your Request Rate Threshold Has Been Exceeded</html>"

        def raise_for_status(self):
            pass
    monkeypatch.setattr(module.httpx, "get", lambda *args, **kwargs: Page())
    filing = Filing(REPORT, "10-Q")
    filing.text_url = "https://www.sec.gov/Archives/x.txt"
    with pytest.raises(module.SECHTMLResponseError):
        module.hold_submission(filing, Pacer(1000))
    assert filing._sgml is None


def test_the_pacer_spaces_turns():
    now, waits = [10.0], []
    pacer = Pacer(2, clock=lambda: now[0], sleep=waits.append)
    for _ in range(3):
        pacer.wait()
    assert waits == [0.5, 1.0]


def test_errors_carry_no_signed_link():
    assert "Signature" not in module._safe(OSError("PUT https://r2.example/k?X-Amz-Signature=abc failed"))
