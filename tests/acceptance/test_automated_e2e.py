from kpi_extractor.evals.local_paths import sources_dir
"""P2-05 end to end on the AUTOMATED path: the pipeline's own reading code (kpi_extractor/evals/native_drive.py drives it;
nothing here builds an evidence payload by hand) over real public SEC bytes, publication on, a recording control plane:

- Apple's 10-Q for the quarter ended June 27, 2026 (accession 0000320193-26-000020): `SymbolPipeline._read_report`
  reads the XBRL breakdowns and segment income from the filing's own XBRL parts (out of SEC's full submission
  0000320193-26-000020.txt), `_l5_xbrl_records` confirms each line's fact in the Inline XBRL document
  https://www.sec.gov/Archives/edgar/data/320193/000032019326000020/aapl-20260627.htm
  (sha256 e91347d8bf8f42c8102d9614aba1654ab5255f53a8f397cef4f09e0d243164a9, 1,018,322 bytes, capture `download`), and
  `publish_readings` builds the request: 15 lines, 15 reproducible `xbrl` records.
- Dell's Q3 FY2027 release (8-K 0001571996-26-000050, EX-99.1
  https://www.sec.gov/Archives/edgar/data/1571996/000157199626000050/exhibit991earnings8kq3fy27.htm, sha256
  915c8af9319bf96a64ac724235cd3f5863edbeb3289ba84df8fbdcd7994daef5, 588,087 bytes as SEC serves it, capture `download`):
  rows stored with the AI-locator's stored locator (table, row, column) — the cell chosen here by its printed row label
  and its "Three Months Ended / October 30, 2026" header, never by value, its value read by code from the cell — get
  `table` evidence from `_l5_keep_exhibit` + `_l5_cell_records`.
The bytes come from the shared source cache ($QUOTIVA_SOURCES); without them those tests skip and the committed
requests are still checked offline. Regenerate: UPDATE_L5_E2E=1 pytest tests/acceptance/test_automated_e2e.py."""
import json
import os
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from kpi_extractor.evidence import evidence_problem
from kpi_extractor.evidence.printed import DEFER, printed_value_problem

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "l5_e2e"
SOURCES = sources_dir()
COMPANY, RUN_ID, PINNED_COMMIT = "co_fixture", "3f7c0a2e-9b1d-4c5e-8a6f-1234567890ab", "00000000e2e0"

AAPL_URL = "https://www.sec.gov/Archives/edgar/data/320193/000032019326000020/aapl-20260627.htm"
AAPL_DIR = SOURCES / "320193" / "0000320193-26-000020"
AAPL_FILES = {"document": AAPL_DIR / "aapl-20260627.htm", "submission": AAPL_DIR / "0000320193-26-000020.txt"}
DELL_URL = "https://www.sec.gov/Archives/edgar/data/1571996/000157199626000050/exhibit991earnings8kq3fy27.htm"
DELL_FILE = SOURCES / "1571996" / "0001571996-26-000050" / "exhibit991earnings8kq3fy27.htm"
DELL_LINES = (("ai_optimized_servers", "AI-Optimized Servers"), ("traditional_servers_networking", "Traditional Servers and Networking"),
              ("storage", "Storage"))


def _write_or_compare(name: str, description: str, request: dict) -> None:
    text = json.dumps({"description": description, "company_id": COMPANY, "run_id": RUN_ID, "request": request},
                      indent=2, sort_keys=True) + "\n"
    path = FIXTURES / name
    if os.environ.get("UPDATE_L5_E2E"):
        path.write_text(text)
    assert path.read_text() == text


@pytest.fixture
def pinned(monkeypatch):
    from kpi_extractor.sources.documents import reader_version
    monkeypatch.setenv("GITHUB_SHA", PINNED_COMMIT)
    reader_version.cache_clear()
    yield
    reader_version.cache_clear()


def aapl_run():
    from kpi_extractor.evals import native_drive as drive
    from kpi_extractor.sources.base import FilingRef
    source = drive.LocalSource({AAPL_URL: AAPL_FILES["document"].read_bytes()},
                               {"0000320193-26-000020": AAPL_FILES["submission"].read_bytes()})
    ref = FilingRef("0000320193-26-000020", "10-Q", date(2026, 7, 31), "periodic_report", AAPL_URL, period_end=date(2026, 6, 27))
    control = drive.RecordingControl(COMPANY, "320193", RUN_ID)
    with drive.publication_on():
        pipeline = drive.pipeline_for(source, control, symbol="FIXT", company_id=COMPANY, cik="320193", fiscal_year_end="0926")
        try:
            reading = drive.read_report(pipeline, ref)
            outcomes = drive.publish(pipeline)
        finally:
            pipeline._prefetch.shutdown(wait=True)
    return reading, pipeline, outcomes, control


def dell_rows(document, accession: str) -> list[dict]:
    """Rows as the AI-locator path stores them: the cell's place, and the value code read from the printed cell."""
    from kpi_extractor.documents.document import parse_number
    table = document.tables["A_T3"]
    assert (table.rows[0][1], table.rows[1][1]) == ("Three Months Ended", "October 30, 2026")
    rows = []
    for key, label in DELL_LINES:
        index = next(i for i, row in enumerate(table.rows) if row and row[0].strip() == label)
        value = parse_number(table.cell(index, 1)).value * table.declared_scale()
        rows.append({"symbol": "FIXT", "group_key": "isg_net_revenue", "kpi_key": key, "fiscal_year": "2027",
                     "fiscal_period": "Q3", "period_end": "2026-10-30", "group_label": "ISG net revenue", "kpi_label": label,
                     "unit": "currency", "currency": "USD", "value": value, "method": "ai", "validation_status": "verified",
                     "source_accession": accession, "filed_at": "2026-11-24", "source_url": DELL_URL,
                     "locator": {"table": "A_T3", "row": index, "col": 1}})
    return rows


def dell_run():
    from kpi_extractor.documents.document import parse_document
    from kpi_extractor.evals import native_drive as drive
    from kpi_extractor.sources.base import FilingRef
    raw = DELL_FILE.read_bytes()
    ref = FilingRef("0001571996-26-000050", "8-K", date(2026, 11, 24), "earnings_release", DELL_URL, period_end=date(2026, 10, 30))
    exhibit = SimpleNamespace(document="exhibit991earnings8kq3fy27.htm", document_type="EX-99.1", url=DELL_URL)
    rows = dell_rows(parse_document(raw.decode("utf-8", errors="replace"), DELL_URL, prefix="A_"), ref.accession)
    control = drive.RecordingControl(COMPANY, "1571996", RUN_ID)
    with drive.publication_on():
        pipeline = drive.pipeline_for(drive.LocalSource({DELL_URL: raw}), control, symbol="FIXT", company_id=COMPANY,
                                      cik="1571996", fiscal_year_end="0130", offset=1)
        try:
            drive.read_cells(pipeline, ref, [exhibit], rows)
            outcomes = drive.publish(pipeline)
        finally:
            pipeline._prefetch.shutdown(wait=True)
    return rows, pipeline, outcomes, control


@pytest.mark.skipif(not all(path.exists() for path in AAPL_FILES.values()), reason="the Apple 10-Q is not in the source cache")
def test_the_automated_xbrl_path_over_apples_10q_builds_the_committed_request(pinned):
    reading, pipeline, outcomes, control = aapl_run()
    assert reading.status == "processed" and (reading.fiscal_year, reading.fiscal_period) == ("2026", "Q3")
    assert len(reading.records) == 15 and all(r["method"] == "xbrl" for r in reading.records)
    assert [e.evidence[0].completeness for e in pipeline.evidenced] == ["reproducible"] * 15
    assert [o["status"] for o in outcomes] == ["sent"], outcomes
    (request,) = control.published()
    (document,) = request["source_documents"]
    assert document["content_sha256"] == "e91347d8bf8f42c8102d9614aba1654ab5255f53a8f397cef4f09e0d243164a9"
    assert document["capture"] == "download" and "archive_key" not in document
    americas = next(o for o in request["observations"] if (o["group_key"], o["kpi_key"]) == ("segment_income", "americas"))
    assert americas["value"] == "21701000000" and americas["evidence"][0]["printed_text"] == "21,701"
    _write_or_compare("automated_aapl_10q_xbrl.json",
                      "Apple 10-Q (quarter ended 2026-06-27) read by the automated report step (_read_report -> "
                      "_l5_xbrl_records -> publish_readings) over SEC's bytes; tests/acceptance/test_automated_e2e.py",
                      request)


@pytest.mark.skipif(not DELL_FILE.exists(), reason="Dell's EX-99.1 is not in the source cache")
def test_the_automated_cell_path_over_dells_release_builds_the_committed_request(pinned):
    rows, pipeline, outcomes, control = dell_run()
    assert [e.evidence[0].completeness for e in pipeline.evidenced] == ["reproducible"] * 3
    assert [o["status"] for o in outcomes] == ["sent"], outcomes
    (request,) = control.published()
    assert [o["value"] for o in request["observations"]] == ["22031000000", "15013000000", "4930000000"]
    assert {e["locator"]["column_header"][1] for o in request["observations"] for e in o["evidence"]} == {"October 30, 2026"}
    _write_or_compare("automated_dell_release_cells.json",
                      "Dell Q3 FY2027 EX-99.1 rows with stored cell locators, evidence by the automated cell path "
                      "(_l5_keep_exhibit -> _l5_cell_records -> publish_readings) over SEC's bytes; "
                      "tests/acceptance/test_automated_e2e.py", request)


# --- the same evidence requirements whichever path built the record (P2-05) -------------------------------------------

ENVELOPE = ("kind", "document_ref", "document", "document_sha256", "printed_text", "reader", "reader_version",
            "reader_config", "source_published_at", "source_published_precision", "source_published_confidence",
            "completeness", "verification", "locator", "disclosure_role")


def _records(name: str):
    fixture = json.loads((FIXTURES / name).read_text())
    request = fixture["request"]
    documents = {d["document_ref"]: d for d in request.get("source_documents", [])}
    return [(o, e, documents.get(e.get("document_ref"))) for o in request["observations"] for e in o["evidence"]], request


@pytest.mark.parametrize("name", ["automated_aapl_10q_xbrl.json", "automated_dell_release_cells.json", "dell_owner_refresh.json",
                                  "pdf_vale_3q26.json"])
def test_every_committed_request_meets_the_same_evidence_requirements(name):
    """Owner-assisted (Dell owner refresh) and automated (Apple XBRL, Dell cells) and the native PDF: one envelope, one
    validator, reproducible only with a reopening in a registered document's bytes, printing the observation's value."""
    records, request = _records(name)
    assert request["contract_version"] == 2 and request["actor"] == {"kind": "extractor", "ref": "extractor"}
    for observation, record, document in records:
        assert evidence_problem(record) is None
        assert set(ENVELOPE) <= set(record), set(ENVELOPE) - set(record)
        assert record["completeness"] == "reproducible" and record["verification"]["method"] == "reopened"
        assert document is not None and document["content_sha256"] == record["document_sha256"]
        assert record.get("accession") == document.get("accession")  # none outside EDGAR (the issuer-site PDF)
        assert (record["source_published_at"], record["source_published_precision"]) == (document["disclosed_at"],
                                                                                         document["disclosed_precision"])
        assert printed_value_problem(record, observation["value"], observation["unit"], observation.get("currency"), DEFER) is None


def test_automated_and_owner_table_records_share_one_locator_shape():
    """The same `table` locator fields whether the owner refresh or the automated cell path read the cell; only the
    owner's carries its mapping (mapping_ref), which the automated path has none of."""
    owner, _ = _records("dell_owner_refresh.json")
    automated, _ = _records("automated_dell_release_cells.json")
    shape = lambda records: {frozenset(r["locator"]) for _, r, _ in records}  # noqa: E731
    assert shape(owner) == shape(automated)
    assert all(r.get("mapping_ref") for _, r, _ in owner) and not any(r.get("mapping_ref") for _, r, _ in automated)
    # The same printed cell read by both paths (Dell's Storage, Q3 FY2027) prints the same text at the same place.
    pick = lambda records: next(r for o, r, _ in records if r["locator"]["row_label"] == "Storage")  # noqa: E731
    mine, theirs = pick(automated), pick(owner)
    assert (mine["printed_text"], mine["locator"]["column_header"][:2]) == (theirs["printed_text"], theirs["locator"]["column_header"][:2])
