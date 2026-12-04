"""The review handoff demonstration, offline from the committed capture and recorded run."""
import json
from pathlib import Path

from kpi_extractor.evals import review_demo
from kpi_extractor.evals.docling_cells import load_fixtures
from kpi_extractor.evals.docling_replay import load_artifact
from kpi_extractor.evidence import evidence_problem

ROOT = Path(__file__).resolve().parents[2] / "evals"


def _items():
    return review_demo.build(load_fixtures(), json.loads((ROOT / "docling_cells.captures.json").read_text()), load_artifact(ROOT / "docling_cells.recorded.json"))


def test_the_diagnostic_cases_become_review_candidates_with_the_expected_holds():
    by = {i["cell"]: i for i in _items()}
    reasons = lambda cell: {h["code"] for h in by[cell]["candidate"]["hold_reasons"]}  # noqa: E731
    assert "unit_unverified" in reasons("BBD-003-tax-3Q25") and "unit_unverified" in reasons("BBD-003-tax-3Q26")
    assert by["BBD-003-tax-3Q25"]["candidate"]["unit_text"] == "RS Million"                     # the table's own unit as read, never inferred
    ase = by["ASX-image015-opinc-ex-Q2"]["candidate"]
    assert {h["code"] for h in ase["hold_reasons"]} >= {"digits_disagree", "period_header_unreadable"}
    readings = {r["reader"]: r["text"] for r in ase["readings"]}
    assert readings["docling"] == "21,932,480" and readings["deepseek-layout"] == "21,932,490"  # both readings shown
    assert ase["column_header"] and ase["source"]["header_bbox"]                                   # the header crop is located
    assert "(411,762)" == {r["reader"]: r["text"] for r in by["ASX-image015-nonop-Q3"]["candidate"]["readings"]}["deepseek-layout"]
    assert "period_header_unreadable" in reasons("RIO-results024-hamersley-Q4") and reasons("RIO-results024-hamersley-Q3") == set()
    ambev = by["ABEV-007-margin"]["candidate"]
    assert "not_scalar" in {h["code"] for h in ambev["hold_reasons"]} and ambev["column_header"] == ["EBITDA", "EBITDA MARGIN"]     # both labels
    assert ambev["raw_amount"] == "+6.9% -30 BPS"
    for control in ("F-2026002-blue-Q3", "F-2026002-modele-9M", "TSM-presentatione004-rev-usd-3Q26", "TSM-presentatione004-rev-twd-3Q26"):
        assert reasons(control) == set()


def test_every_candidate_is_partial_evidence_and_never_published():
    for item in _items():
        c = item["candidate"]
        assert c["published"] is False and evidence_problem(c["evidence"]) is None and c["evidence"]["completeness"] == "partial"
        assert c["source"]["document_sha256"] and c["source"]["page_size"] and c["source"]["origin"] == "top_left" and c["provenance"]["models"]
        assert c["reviewer_checks"] == sorted(set(c["reviewer_checks"]), key=c["reviewer_checks"].index)


def test_the_static_page_renders_without_images(tmp_path):
    review_demo.write_html(_items(), {}, tmp_path / "r.html")
    text = (tmp_path / "r.html").read_text()
    assert "RS Million" in text and "21,932,490" in text and "No hold" in text
