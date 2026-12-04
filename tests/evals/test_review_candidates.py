"""Review candidates (quality/review_candidates.py): evidence-compatible records kept apart from observations and events."""
import ast
from pathlib import Path

from kpi_extractor.evidence import Evidence, ModelRef, PageLocator, PageReader, evidence_problem
from kpi_extractor.quality import review_candidates as rc


def _evidence():
    locator = PageLocator(space="image_pixels", page_size={"width": 824, "height": 1166}, origin="top_left", bbox=(487.0, 437.0, 522.0, 459.0),
                          label={"series": "Income Tax / Social Contribution", "category": "3Q25"}, value_source="ocr",
                          readers=(PageReader("docling", "2.155.0", "rapidocr"),), image="bbdpr3q266k_003.jpg", column_header=("3Q25",))
    return Evidence(locator=locator, printed_text="(1,574)", reader="docling", reader_version="docling-adapter/1", reader_config="sha256:" + "a" * 64,
                    source_published_at=None, completeness="partial", document="bbdpr3q266k_003.jpg", document_sha256="d" * 64,
                    unit_text="RS Million", models=(ModelRef("rapidocr:PP-OCRv6", "3.10.0", "read"),)).payload()


def _candidate(**kw):
    readings = [rc.ReaderReading("docling", "rapidocr", "(1,574)"), rc.ReaderReading("rapidocr-x2", "rapidocr", "(1.574)"),
                rc.ReaderReading("deepseek-layout", "deepseek", "(1,574)")]
    base = dict(case="BBD-003 3Q25", evidence=_evidence(), readings=readings, hold_reasons=["unit_unverified", "digits_disagree", "unit_unverified"],
                period_sought="3Q25", header_bbox=(480.0, 150.0, 530.0, 165.0))
    base.update(kw)
    return rc.build_candidate(**base)


def test_a_candidate_carries_everything_a_reviewer_needs_to_reopen_the_cell():
    payload = _candidate().payload()
    assert payload["published"] is False and payload["candidate_id"].startswith("rc_")
    source = payload["source"]
    assert source["document_sha256"] == "d" * 64 and source["image"] == "bbdpr3q266k_003.jpg" and source["bbox"] == [487.0, 437.0, 522.0, 459.0]
    assert source["space"] == "image_pixels" and source["origin"] == "top_left" and source["page_size"] == {"width": 824, "height": 1166}
    assert source["crop_transform"] is None and source["header_bbox"] == [480.0, 150.0, 530.0, 165.0]
    assert payload["row_label"] == "Income Tax / Social Contribution" and payload["column_header"] == ["3Q25"]
    assert payload["unit_text"] == "RS Million" and payload["raw_amount"] == "(1,574)" and payload["period_sought"] == "3Q25"
    assert [r["reader"] for r in payload["readings"]] == ["docling", "rapidocr-x2", "deepseek-layout"]     # every reader's reading
    assert [h["code"] for h in payload["hold_reasons"]] == ["unit_unverified", "digits_disagree"]
    assert payload["reviewer_checks"] == ["unit and scale", "amount digits"]                              # review effort
    assert payload["provenance"]["reader"] == "docling" and payload["provenance"]["models"]
    assert evidence_problem(payload["evidence"]) is None and payload["evidence"]["completeness"] == "partial"


def test_the_review_region_stays_inside_the_page():
    region = rc.review_region((5, 5, 40, 20), {"width": 100, "height": 60})
    assert region == {"x": 0.0, "y": 0.0, "width": 100.0, "height": 60.0}


def test_a_candidate_has_no_observation_or_event_identity_and_cannot_be_published():
    fields = set(_candidate().payload())
    assert not fields & {"observation_id", "event_id", "event", "value", "available_at"}
    assert rc.PUBLISHED is False
    assert rc.ReviewCandidate.__dataclass_fields__["published"].init is False


def test_the_module_imports_no_publication_or_storage_code():
    tree = ast.parse(Path(rc.__file__).read_text())
    imported = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)] + [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    assert not any(part in ("publication", "store", "control", "ops", "steps") for name in imported for part in name.split("."))
