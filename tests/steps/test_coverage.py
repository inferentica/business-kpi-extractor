"""The coverage entry (steps/coverage.py) the acceptance lane calls: the real owner refresh and publish step offline."""
from kpi_extractor.steps.coverage import RecordingPlane, measure, owner_coverage, pipeline_coverage
from tests.steps.test_publish_nine_months import ANNUAL, COMPANY, Q3, YEAR, NINE, captured, frame
from tests.owner.test_owner_refresh import SOURCES, _owner_row, _stored
from kpi_extractor.owner.resolve import facts_of


def test_owner_coverage_counts_each_path_from_the_real_refresh():
    stored = _stored() + [_owner_row("segments", k, "2026", "Q3", "2026-09-30", v) for k, v in (("alpha", 700.0), ("beta", 500.0))]
    facts = {ANNUAL.accession: facts_of(frame(YEAR)), Q3.accession: facts_of(frame(NINE))}
    parts = {ANNUAL.accession: captured(ANNUAL, YEAR), Q3.accession: captured(Q3, NINE)}
    result = owner_coverage("FAKE", {"model": "owner", "version": 3, "sources": SOURCES}, stored,
                            {Q3.accession: {"accession": Q3.accession, "status": "processed"}}, [Q3, ANNUAL], [],
                            facts=lambda ref: facts[ref.accession], document=lambda ref: None,
                            capture=lambda ref: parts[ref.accession], company_id=COMPANY)
    summary = result["summary"]
    assert summary["owner_xbrl"]["decisions"] == {"published": 2} and summary["owner_xbrl"]["evidence_complete"] == 2
    assert summary["owner_fy_less_9m"]["decisions"] == {"published": 4} and summary["owner_fy_less_9m"]["request_built"] == 4
    assert len(result["requests"]) == 1 and len(result["rows"]) == 4


def test_without_captured_bytes_every_reading_is_reported_not_published():
    stored = _stored() + [_owner_row("segments", k, "2026", "Q3", "2026-09-30", v) for k, v in (("alpha", 700.0), ("beta", 500.0))]
    facts = {ANNUAL.accession: facts_of(frame(YEAR)), Q3.accession: facts_of(frame(NINE))}
    result = owner_coverage("FAKE", {"model": "owner", "version": 3, "sources": SOURCES}, stored,
                            {Q3.accession: {"accession": Q3.accession, "status": "processed"}}, [Q3, ANNUAL], [],
                            facts=lambda ref: facts[ref.accession], document=lambda ref: None, capture=None,
                            company_id=COMPANY)
    assert result["requests"] == []
    assert {(o["path"], o["decision"]) for o in result["outcomes"]} == {("owner_xbrl", "v1_only"),
                                                                       ("owner_fy_less_9m", "v1_only")}


def test_measure_and_pipeline_coverage_are_pure():
    assert measure([], [], company_id=COMPANY) == {"outcomes": [], "summary": {}, "requests": []}
    assert pipeline_coverage(object()) == {"outcomes": [], "summary": {}}
    plane = RecordingPlane(company_id=COMPANY)
    assert plane.call("l5_slots")["company_id"] == COMPANY and plane.requests() == []
