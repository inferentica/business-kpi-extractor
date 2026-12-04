"""XBRL figures get their evidence from the very fact they were read from: the owner refresh's mapped fact
(owner/read_evidence.py) and the automated lane's breakdown lines (steps/l5_evidence.py), each the facts frame's row
confirmed in the report's Inline XBRL bytes (tests/fixtures/inline_xbrl_small.htm, made up)."""
from datetime import date
from pathlib import Path

import pandas as pd

from kpi_extractor.evidence import evidence_problem
from kpi_extractor.owner.periods import Reading
from kpi_extractor.owner.read_evidence import reading_evidence
from kpi_extractor.owner.resolve import facts_of, resolve_xbrl
from kpi_extractor.owner.sources import XbrlSource
from kpi_extractor.sources.base import FilingRef
from kpi_extractor.sources.capture import CapturedFiling, capture_part
from kpi_extractor.steps.l5_evidence import AutomatedEvidence, breakdown_fact_row

RAW = (Path(__file__).resolve().parents[1] / "fixtures" / "inline_xbrl_small.htm").read_bytes()
REF = FilingRef("0000123456-26-000001", "10-Q", date(2026, 7, 30), "periodic_report", "https://example.test/ex-20260630.htm",
                period_end=date(2026, 6, 30))


def frame(**change) -> pd.DataFrame:
    row = {"concept": "us-gaap:OperatingIncomeLoss", "context_ref": "c-2", "unit_ref": "usd", "currency": "USD", "decimals": "-6",
           "value": "21701000000", "numeric_value": 21701000000.0, "period_type": "duration", "period_start": "2026-04-01",
           "period_end": "2026-06-30", "entity_identifier": "0000123456", "fact_id": "f-2",
           "dim_us-gaap_StatementBusinessSegmentsAxis": "ex:AmericasSegmentMember",
           "dim_srt_ConsolidationItemsAxis": "us-gaap:OperatingSegmentsMember", **change}
    return pd.DataFrame([row])


def captured() -> CapturedFiling:
    return CapturedFiling({"": capture_part(RAW, prefix="", ref=REF, company_id="co_test", cik="123456",
                                            document="ex-20260630.htm", document_type="10-Q", url=REF.source_url)})


def test_an_owner_xbrl_line_gets_the_evidence_of_the_fact_it_read():
    source = XbrlSource(concepts=["OperatingIncomeLoss"], members={"StatementBusinessSegmentsAxis": "AmericasSegmentMember"},
                        ignore=["OperatingSegmentsMember"])
    found = resolve_xbrl(facts_of(frame()), source, date(2026, 6, 30), "quarter")
    assert found.status == "one" and found.value == 21701000000.0 and found.fact.row["context_ref"] == "c-2"
    evidence, part = reading_evidence(Reading(found, "report", REF, "", 1e6, source), None, captured(), "segment_income.americas")
    payload = evidence.payload()
    assert evidence.completeness == "reproducible" and evidence_problem(payload) is None
    assert payload["printed_text"] == "21,701" and payload["locator"]["fact_id"] == "f-2"
    assert payload["mapping_ref"].startswith("sources:v1:segment_income.americas@") and part.prefix == ""
    assert reading_evidence(Reading(found, "report", REF, "", 1e6, source), None, None, "x") is None  # no bytes kept


def test_a_breakdown_line_finds_its_fact_by_concept_member_and_period_never_by_value_alone():
    facts = frame()
    row = breakdown_fact_row(facts, "us-gaap:OperatingIncomeLoss", "ex:AmericasSegmentMember", date(2026, 6, 30), False,
                             21701000000.0)
    assert row["fact_id"] == "f-2"
    assert breakdown_fact_row(facts, "us-gaap:OperatingIncomeLoss", "ex:AmericasSegmentMember", date(2026, 6, 30), True,
                              21701000000.0) is None  # a year's line is no quarter's fact
    assert breakdown_fact_row(facts, "us-gaap:OperatingIncomeLoss", "ex:EuropeSegmentMember", date(2026, 6, 30), False,
                              21701000000.0) is None  # the same figure on another member is not it
    assert breakdown_fact_row(facts, "us-gaap:OperatingIncomeLoss", "ex:AmericasSegmentMember", date(2026, 6, 30), False,
                              21000000000.0) is None  # a line summed from several members has no one fact


def test_the_automated_lane_attaches_xbrl_evidence_to_its_breakdown_records():
    class Pipeline(AutomatedEvidence):
        _l5_company = ("co_test", "123456")

        def __init__(self):
            self.evidenced, self.kept = [], captured()

        def _capture_report(self, ref):
            pass

        def _owner_captured(self, ref):
            return self.kept

    record = {"group_key": "segment_income", "kpi_key": "americas", "fiscal_year": "2026", "fiscal_period": "Q2",
              "value": 21701000000.0, "method": "xbrl", "validation_status": "verified",
              "locator": {"concept": "us-gaap:OperatingIncomeLoss", "member": "ex:AmericasSegmentMember"}}
    pipeline = Pipeline()
    pipeline._l5_xbrl_records(REF, frame(), [record, {**record, "kpi_key": "other", "locator": {}}], date(2026, 6, 30), False)
    (reading,) = pipeline.evidenced
    assert reading.row is record and reading.evidence[0].completeness == "reproducible"
    assert reading.documents[0]["content_sha256"] == pipeline.kept.parts[""].source.content_sha256
    off = Pipeline()
    off._l5_company = None
    off._l5_xbrl_records(REF, frame(), [record], date(2026, 6, 30), False)
    assert off.evidenced == []


def test_a_stored_cell_reading_gets_table_evidence_from_its_documents_bytes():
    """The AI-locator and replay paths store a cell (table, row, column) read from a filing's exhibits: the run's stored
    verified rows that changed get evidence from that parsed exhibit and its bytes (Dell's real Q3 FY2027 release)."""
    import gzip
    from types import SimpleNamespace

    from kpi_extractor.documents.document import parse_document
    html = gzip.open(Path(__file__).resolve().parents[1] / "owner" / "fixtures" / "dell_q3fy27_8k_ex991.htm.gz", "rt").read()
    release = FilingRef("0001571996-26-000050", "8-K", date(2026, 11, 24), "earnings_release", "https://www.sec.gov/x.htm")
    document = parse_document(html, release.source_url, prefix="A_")
    table = next(t for t in document.tables.values() if any("Storage" in (r[0] if r else "") for r in t.rows))
    row_index = next(i for i, r in enumerate(table.rows) if r and r[0].strip() == "Storage")
    col = next(c for c in range(1, len(table.rows[row_index])) if table.cell(row_index, c))
    stored = {"group_key": "isg_lines", "kpi_key": "storage", "fiscal_year": "2027", "fiscal_period": "Q3", "value": 4.93e9,
              "validation_status": "verified", "method": "ai", "source_accession": release.accession,
              "locator": {"table": table.id, "row": row_index, "col": col}}

    class Pipeline(AutomatedEvidence):
        _l5_company = ("co_synthetic_dell", "1571996")

        def __init__(self):
            self.evidenced, self.values = [], {("isg_lines", "storage", "2027", "Q3"): stored}
            self.store, self._documents = SimpleNamespace(_loaded={}), {release.accession: document}

    pipeline = Pipeline()
    pipeline._l5_keep_exhibit(release, "A_", SimpleNamespace(document="ex991.htm", document_type="EX-99.1",
                                                             url=release.source_url), html)
    pipeline._l5_cell_records()
    (reading,) = pipeline.evidenced
    payload = reading.evidence[0].payload()
    assert reading.evidence[0].completeness == "reproducible" and evidence_problem(payload) is None
    assert payload["locator"]["row_label"] == "Storage" and payload["document"] == "ex991.htm"
