from kpi_extractor.evals.local_paths import sources_dir
"""P2-01 on a real native PDF: an actual public financial disclosure read by the native-PDF reader, its figure's `page`
evidence reopened in the exact downloaded bytes, and a contract-v2 publication request built by the real builder
(steps/publish.publish_readings -> ops/publication.PublicationRequest), golden-filed for the backend's replay.

Source (public, the issuer's own site; capture `download`, never claimed as archived):
  Vale S.A., "3Q26 Quarterly Results" (IFRS, English), dated "Rio de Janeiro, October 29th, 2026"
  https://valebasemetals.com/wp-content/uploads/2026/10/vale_ifrs_3q26_eng_1.pdf
  sha256 0e509adafc1673317e7252def56198782759b468c03d22c38ca2ed623192e225, 1,674,755 bytes, 42 pages, text layer
  (pdfplumber), page 7 MediaBox 595.44 x 841.68 pt, /Rotate 0.
The figure (checked on the rendered page): page 7, table "Total CAPEX", header cell "US$ million", row "Copper" (a line
under "Vale Base Metals"), column "3Q26" (third quarter of 2026; Vale's fiscal year is the calendar year, the report's
debt table is "as of September 30th, 2026"), printed "138". So 138,000,000 USD, Q3 2026, period end 2026-09-30.
The PDF is cached in $QUOTIVA_SOURCES/web/valebasemetals.com/ (not committed: a 1.6 MB issuer document); without
it the reading test skips and the committed request is still checked offline.

Regenerate after an intended change: UPDATE_L5_E2E=1 pytest tests/acceptance/test_pdf_real_source.py."""
import json
import os
from pathlib import Path

import pytest

from kpi_extractor.evidence import evidence_problem
from kpi_extractor.evidence.printed import DEFER, printed_value_problem

OUT = Path(__file__).resolve().parents[1] / "fixtures" / "l5_e2e" / "pdf_vale_3q26.json"
PDF = sources_dir() / "web" / "valebasemetals.com" / "vale_ifrs_3q26_eng_1.pdf"
URL = "https://valebasemetals.com/wp-content/uploads/2026/10/vale_ifrs_3q26_eng_1.pdf"
SHA256 = "0e509adafc1673317e7252def56198782759b468c03d22c38ca2ed623192e225"
COMPANY = "co_fixture"                              # the backend control tests' fixture company
RUN_ID = "3f7c0a2e-9b1d-4c5e-8a6f-1234567890ab"     # the backend control tests' run
PINNED_COMMIT = "00000000e2e0"                      # a fixed code version, so the request does not change per commit
VALE_CIK = "917851"                                 # Vale S.A. on EDGAR (the document itself is the issuer's site copy)
PAGE, PRINTED, NEAR = 7, "138", (255.4, 696.1)      # NEAR: the word's centre in stored page points (bottom-left origin)


def _cached() -> bytes | None:
    if not PDF.exists():
        return None
    raw = PDF.read_bytes()
    import hashlib
    return raw if hashlib.sha256(raw).hexdigest() == SHA256 else None


def _request(monkeypatch, raw: bytes) -> tuple[dict, object]:
    from kpi_extractor.documents.page_records import PageSource, reopen_page
    from kpi_extractor.documents.pdf_pages import read_pdf_page
    from kpi_extractor.readers.page_evidence import pdf_value_evidence
    from kpi_extractor.sources.documents import SourceDocument, reader_version
    from kpi_extractor.steps import publish as step
    from tests.steps.test_publish_step import Control

    monkeypatch.setenv("GITHUB_SHA", PINNED_COMMIT)
    reader_version.cache_clear()
    document = SourceDocument.from_bytes(raw, company_id=COMPANY, cik=VALE_CIK, document="vale_ifrs_3q26_eng_1.pdf",
                                         document_type="quarterly-report", url=URL, capture="download",
                                         disclosed_at="2026-10-29", disclosed_precision="date", disclosed_basis="company_site")
    source = PageSource(document=document.document, content=raw, document_ref=document.document_ref, accession=None,
                        published_at=document.disclosed_at, published_precision="date", published_confidence="source")
    page = read_pdf_page(raw, PAGE)
    # The row and column are the page's own printed labels; the reader also finds them from the words around the value.
    evidence = pdf_value_evidence(source, page, PRINTED, reader_version=reader_version(), near=NEAR,
                                  series="Copper", category="3Q26", header=("3Q26",), unit_text="US$ million")
    assert evidence is not None and evidence.completeness == "reproducible", evidence
    assert reopen_page(evidence.locator, raw) == PRINTED
    row = {"symbol": "FIXT", "group_key": "capex", "kpi_key": "copper", "fiscal_year": "2026", "fiscal_period": "Q3",
           "period_end": "2026-09-30", "group_label": "Total CAPEX", "kpi_label": "Copper", "unit": "currency",
           "currency": "USD", "value": 138000000.0, "method": "pdf", "validation_status": "verified",
           "source_accession": None, "filed_at": "2026-10-29"}
    control = Control()
    control.answer = {"slots": [], "basis_defaults": [], "companies": [{"company_id": COMPANY, "cik": VALE_CIK}],
                      "company_id": COMPANY}
    outcomes = step.publish_readings(control, [step.EvidencedReading(row, (evidence,), documents=(document.payload(),))],
                                     run_id=RUN_ID, job="extract:FIXT", env={"L5_PUBLISH_ENABLED": "true"},
                                     log=lambda *_: None)
    reader_version.cache_clear()
    assert [o["status"] for o in outcomes] == ["sent"], outcomes
    (request,) = control.published()
    return request, evidence


@pytest.mark.skipif(_cached() is None, reason="the Vale 3Q26 PDF is not in the shared source cache")
def test_a_real_native_pdf_figure_becomes_the_committed_request(monkeypatch):
    pytest.importorskip("pdfplumber")
    raw = _cached()
    request, evidence = _request(monkeypatch, raw)
    payload = evidence.payload()
    locator = payload["locator"]
    assert (locator["page"], locator["space"], locator["origin"], locator["rotation"]) == (7, "pdf_points", "bottom_left", 0)
    assert locator["page_size"] == {"width": 595.44, "height": 841.68} and locator["value_source"] == "text_layer"
    assert locator["label"] == {"series": "Copper", "category": "3Q26"}
    # The words around it say the same as the labels given: the reader finds the row and column on its own.
    from kpi_extractor.documents.page_records import PageSource
    from kpi_extractor.documents.pdf_pages import read_pdf_page
    from kpi_extractor.readers.page_evidence import pdf_value_evidence
    found = pdf_value_evidence(PageSource("x.pdf", raw), read_pdf_page(raw, PAGE), PRINTED, reader_version="t", near=NEAR)
    assert found.payload()["locator"]["label"]["series"] == "Copper" and found.payload()["locator"]["column_header"][0] == "3Q26"
    (document,) = request["source_documents"]
    assert (document["content_sha256"], document["byte_length"], document["capture"]) == (SHA256, 1674755, "download")
    assert "archive_key" not in document and document["url"] == URL
    text = json.dumps({"description": "Vale 3Q26 Quarterly Results PDF (issuer site download), page 7 Total CAPEX, Copper, "
                                      "3Q26 = 138 (US$ million); built by tests/acceptance/test_pdf_real_source.py; company "
                                      "and run are the backend control tests' fixtures",
                       "source": {"url": URL, "sha256": SHA256, "bytes": 1674755, "page": PAGE, "capture": "download",
                                  "reader": "pdf-layout (pdfplumber text layer)"},
                       "company_id": COMPANY, "run_id": RUN_ID, "request": request}, indent=2, sort_keys=True) + "\n"
    if os.environ.get("UPDATE_L5_E2E"):
        OUT.write_text(text)
    assert OUT.read_text() == text


def test_the_committed_pdf_request_is_valid_offline():
    """Without the PDF: the committed request's evidence passes the validator and prints its value at its scale."""
    fixture = json.loads(OUT.read_text())
    request = fixture["request"]
    assert request["contract_version"] == 2 and request["actor"]["kind"] == "extractor"
    (observation,) = request["observations"]
    (record,) = observation["evidence"]
    assert evidence_problem(record) is None and record["completeness"] == "reproducible" and record["kind"] == "page"
    assert printed_value_problem(record, observation["value"], observation["unit"], observation.get("currency"), DEFER) is None
    assert record["verification"]["reopened_text"] == "138" and record["document_sha256"] == SHA256
    assert (observation["value"], observation["currency"], observation["period_end"]) == ("138000000", "USD", "2026-09-30")
    assert request["events"] == [{"type": "PUBLISH", "observation": "o1", "predecessor_event_id": None,
                                  "reason_code": "first_disclosure"}]
