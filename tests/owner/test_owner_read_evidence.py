"""The owner-locked refresh builds each written figure's evidence from its own reading (owner/read_evidence.py), and the
whole path runs end to end: archived source bytes -> reader -> typed evidence -> validation -> request -> control plane.

Dell's Q3 FY2027 release (8-K 0001571996-26-000050, the repository's copy of its EX-99.1): every figure the refresh
writes from its tables reopens in those exact bytes. The rows are the same with and without evidence."""
import gzip
import json
from datetime import date
from types import SimpleNamespace

import pandas as pd

from kpi_extractor.documents.document import parse_document
from kpi_extractor.evidence import evidence_problem
from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.pipeline import SymbolPipeline
from kpi_extractor.sources.capture import CapturedFiling, capture_part, disclosure
from kpi_extractor.steps import publish as step
from tests.owner.mappings import by_line, owner_mappings
from tests.owner.test_owner_refresh import FIXTURES, SOURCES, _dell, _fact, _report, _stored
from tests.steps.test_publish_step import Control

COMPANY = "co_synthetic_dell"  # a made-up company ID


def _plan(capture: bool):
    values, spec, release, q2, _html = _dell()
    raw = gzip.open(FIXTURES / "dell_q3fy27_8k_ex991.htm.gz", "rb").read()  # the exhibit's bytes as fetched
    html = raw.decode("utf-8", errors="replace")                            # the text the reader parses
    document = parse_document(html, release.source_url)
    filings = {q2.accession: {"accession": q2.accession, "status": "processed", "document_role": "periodic_report"}}
    captured = CapturedFiling({"": capture_part(raw, prefix="", ref=release, company_id=COMPANY, cik="1571996",
                                                document="exhibit991earnings8kq3fy27.htm", document_type="EX-99.1",
                                                url=release.source_url, capture="fixture", text_read=html)})
    refresh = OwnerRefresh("DELL", spec, values["before"], filings, facts=lambda ref: None,
                           document=lambda ref: document if ref is release else None,
                           capture=(lambda ref: captured if ref is release else None) if capture else None,
                           mappings=by_line(owner_mappings(COMPANY, spec)))
    return refresh, refresh.plan([q2], [release]), captured


def test_every_figure_read_from_dells_release_tables_reopens_in_its_bytes():
    refresh, plan, captured = _plan(True)
    evidenced = refresh.evidenced(plan)
    assert plan.rows and len(evidenced) == len(plan.rows) == 12
    source = captured.parts[""].source
    assert source.byte_length == 587848 and source.disclosed_precision == "date" and source.disclosed_at == "2026-11-24"
    for row, evidence, registered in evidenced:
        payload = evidence.payload()
        assert evidence.completeness == "reproducible" and evidence_problem(payload) is None, row["kpi_key"]
        assert payload["document_sha256"] == source.content_sha256 and registered is source
        assert payload["mapping_ref"].startswith(f"sources:spec2:{row['group_key']}.{row['kpi_key']}@")
        assert payload["locator"]["column_header"][-1] == "October 30, 2026"


def test_the_rows_are_the_same_with_and_without_evidence():
    assert _plan(True)[1].rows == _plan(False)[1].rows
    assert _plan(False)[1].evidence == {}


def test_dells_release_publishes_end_to_end_through_the_control_plane():
    refresh, plan, _ = _plan(True)
    readings = [step.EvidencedReading(row, (evidence,), documents=(source.payload(),))
                for row, evidence, source in refresh.evidenced(plan)]
    control = Control()
    control.answer = {"slots": [], "basis_defaults": [], "company_id": COMPANY}
    outcomes = step.publish_readings(control, readings, run_id="run-synthetic", job="extract:DELL",
                                     env={"L5_PUBLISH_ENABLED": "true"}, log=lambda *_: None)
    assert [o["status"] for o in outcomes] == ["sent"]
    (request,) = control.published()
    assert len(request["observations"]) == 12 and len(request["source_documents"]) == 1
    assert all(e["completeness"] == "reproducible" for o in request["observations"] for e in o["evidence"])
    assert {o["basis_ref"] for o in request["observations"]} <= {f"basis:{COMPANY}:{g}:1" for g in
                                                                 ("isg_lines", "csg_lines", "segment_income", "rev_type",
                                                                  "segments")}


def test_disclosure_is_edgars_acceptance_time_when_the_filing_has_it():
    _, _, release, _, _ = _dell()
    assert disclosure(release) == ("2026-11-24", "date", "filing_date")
    release.filing = SimpleNamespace(acceptance_datetime="2026-11-24T21:05:12.000Z")
    assert disclosure(release) == ("2026-11-24T21:05:12Z", "second", "edgar_acceptance")


def _owner_run(env_on: bool, monkeypatch):
    if env_on:
        monkeypatch.setenv("L5_PUBLISH_ENABLED", "true")
    else:
        monkeypatch.delenv("L5_PUBLISH_ENABLED", raising=False)

    class Source:
        language = "en"

        def earnings_releases(self, *args, **kwargs):
            return []

        def interim_reports(self, *args, **kwargs):
            return []

        def report_html(self, ref, archive=None):
            return "<html><body><p>The report.</p></body></html>"

        def tagged_facts(self, ref, archive=None):
            return SimpleNamespace(facts=SimpleNamespace(to_dataframe=lambda: pd.DataFrame([
                _fact(700.0, "2026-07-01", "2026-09-30", seg="fake:AlphaMember"),
                _fact(500.0, "2026-07-01", "2026-09-30", seg="fake:BetaMember"),
                _fact(1200.0, "2026-07-01", "2026-09-30")])), entity_info={})

    control = Control()
    control.answer = {"slots": [], "basis_defaults": [], "company_id": "co_synthetic_fake"}
    pipeline = SymbolPipeline(control, "FAKE", quarters=4, force=False, log=lambda *_: None, source=Source(),
                              today=date(2026, 11, 1))
    pipeline.profile = SimpleNamespace(name="Fake", fiscal_year_end="1231", foreign=False, cik=1)
    stored = _stored()
    state = {"spec": {"model": "owner", "version": 3, "sources": SOURCES}, "values": stored, "ownerRejected": [], "cik": 1}
    pipeline.store.load(stored, [{"accession": "acc-2026Q2", "status": "processed"}])
    pipeline._l5_start(state)
    pipeline._run_owner(state, None, [], {}, [_report()])
    return control


def test_the_store_payloads_are_byte_identical_with_the_flag_on_or_off(monkeypatch):
    off, on = _owner_run(False, monkeypatch), _owner_run(True, monkeypatch)
    stores = lambda control: [json.dumps(payload, sort_keys=True, default=str) for op, payload in control.calls if op == "store"]
    assert stores(off) == stores(on) and stores(off)
    assert [op for op, _ in off.calls if op not in ("store",)] == []
    # With it on: the slots are read once; these synthetic facts name no context, so no evidence and nothing published.
    assert [op for op, _ in on.calls if op != "store"] == ["l5_slots"]
