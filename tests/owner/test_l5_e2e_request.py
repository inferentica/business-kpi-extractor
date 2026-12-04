"""The cross-repository end-to-end request (contracts X-5, Phase 2): the owner refresh's real path over Dell's archived
release bytes — reader -> typed evidence -> validation -> request — produces exactly the request committed in
tests/fixtures/l5_e2e/dell_owner_refresh.json. The backend (quotiva-co/quotiva supabase/tests/contracts/e2e-v2/, a copy of
that file) replays it through the control plane's `publish` operation into L5 on a real database.

Regenerate after an intended change: UPDATE_L5_E2E=1 pytest tests/owner/test_l5_e2e_request.py, then copy the file."""
import gzip
import json
import os
from pathlib import Path

from kpi_extractor.documents.document import parse_document
from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.sources.capture import CapturedFiling, capture_part
from kpi_extractor.sources.documents import reader_version
from kpi_extractor.steps import publish as step
from tests.owner.mappings import by_line, owner_mappings
from tests.owner.test_owner_refresh import FIXTURES, _dell
from tests.steps.test_publish_step import Control

OUT = Path(__file__).resolve().parents[1] / "fixtures" / "l5_e2e" / "dell_owner_refresh.json"
COMPANY = "co_fixture"                              # the backend control tests' fixture company (ticker FIXT)
RUN_ID = "3f7c0a2e-9b1d-4c5e-8a6f-1234567890ab"     # the backend control tests' run
PINNED_COMMIT = "00000000e2e0"                      # a fixed code version, so the request does not change per commit


def _request(monkeypatch) -> dict:
    monkeypatch.setenv("GITHUB_SHA", PINNED_COMMIT)
    reader_version.cache_clear()   # the version is cached per process: another test may have read it first
    values, spec, release, q2, _html = _dell()
    raw = gzip.open(FIXTURES / "dell_q3fy27_8k_ex991.htm.gz", "rb").read()
    html = raw.decode("utf-8", errors="replace")
    document = parse_document(html, release.source_url)
    filings = {q2.accession: {"accession": q2.accession, "status": "processed", "document_role": "periodic_report"}}
    captured = CapturedFiling({"": capture_part(raw, prefix="", ref=release, company_id=COMPANY, cik="1571996",
                                                document="exhibit991earnings8kq3fy27.htm", document_type="EX-99.1",
                                                url=release.source_url, capture="fixture", text_read=html)})
    refresh = OwnerRefresh("DELL", spec, values["before"], filings, facts=lambda ref: None,
                           document=lambda ref: document if ref is release else None,
                           capture=lambda ref: captured if ref is release else None,
                           mappings=by_line(owner_mappings(COMPANY, spec)))
    plan = refresh.plan([q2], [release])
    readings = [step.EvidencedReading(row, (evidence,), documents=(source.payload(),))
                for row, evidence, source in refresh.evidenced(plan)]
    control = Control()
    control.answer = {"slots": [], "basis_defaults": [], "companies": [{"company_id": COMPANY, "cik": "1571996"}],
                      "company_id": COMPANY, "owner_mappings": owner_mappings(COMPANY, spec)}
    outcomes = step.publish_readings(control, readings, run_id=RUN_ID, job="extract:FIXT",
                                     env={"L5_PUBLISH_ENABLED": "true"}, log=lambda *_: None)
    assert [o["status"] for o in outcomes] == ["sent"], outcomes
    assert {o["decision"] for o in step.outcomes_of(outcomes)} == {"published"}
    (request,) = control.published()
    reader_version.cache_clear()
    return request


def test_the_end_to_end_request_is_the_committed_one(monkeypatch):
    request = _request(monkeypatch)
    assert len(request["observations"]) == 12 and len(request["source_documents"]) == 1
    text = json.dumps({"description": "Dell Q3 FY2027 owner refresh from the EX-99.1 bytes, built by the extractor's real "
                                      "path (tests/owner/test_l5_e2e_request.py); company and run are the backend "
                                      "control tests' fixtures", "company_id": COMPANY, "run_id": RUN_ID,
                       "request": request}, indent=2, sort_keys=True) + "\n"
    if os.environ.get("UPDATE_L5_E2E"):
        OUT.write_text(text)
    assert OUT.read_text() == text
