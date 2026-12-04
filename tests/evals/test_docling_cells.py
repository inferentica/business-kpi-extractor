"""The Docling cell-level evaluation harness (evals/docling_cells.py) without Docling: fixtures, replay and scoring."""
import json
from pathlib import Path

import pytest

from kpi_extractor.evals import docling_cells as dc
from kpi_extractor.evals.docling_replay import current_status, deepseek_tables, load_artifact, locate_deepseek_cell, replay_page, words_in
from kpi_extractor.readers.docling import default_config
from kpi_extractor.readers.docling.config import LAYOUT_REVISION, LAYOUT_SHA256, RAPIDOCR_FILES, TABLEFORMER_REVISION, TABLEFORMER_SHA256

ROOT = Path(__file__).resolve().parents[2] / "evals"


def test_fixtures_are_the_25_handoff_cells():
    fx = dc.load_fixtures()
    cells = fx["cells"]
    assert len(cells) == 25 and sum(c["kind"] == "scalar" for c in cells) == 24 and sum(c["kind"] == "range" for c in cells) == 1
    assert sum(c["current_agreement"] == "accepted" for c in cells) == 18 and sum(c["current_agreement"] == "held" for c in cells) == 6
    assert len({c["id"] for c in cells}) == 25 and set(fx["exhibits"]) == {c["exhibit"] for c in cells} and len(fx["exhibits"]) == 6
    for c in cells:
        width, height = fx["exhibits"][c["exhibit"]]["pixels"]
        assert 0 < c["center"][0] < width and 0 < c["center"][1] < height
        assert c["printed"] and c["row"] and c["column_header"] and c["period"] and c["unit"]
        assert (c["hold_reason"] is not None) == (c["current_agreement"] != "accepted")
    for ex in fx["exhibits"].values():
        assert len(ex["sha256"]) == 64 and ex["bytes"] == ex["recorded_bytes"] and ex["url"].startswith("https://www.sec.gov/Archives/edgar/data/")


def test_the_pinned_configuration_agrees_with_the_model_lock():
    lock = json.loads((ROOT / "docling_models.lock.json").read_text())
    by_role = {m["role"]: m for m in lock["models"]}
    assert by_role["layout"]["revision"] == LAYOUT_REVISION and by_role["tableformer"]["revision"] == TABLEFORMER_REVISION
    files = {f["file"]: f["sha256"] for m in lock["models"] for f in m["files"]}
    assert files["model.safetensors"] == LAYOUT_SHA256 and files["model_artifacts/tableformer/accurate/tableformer_accurate.safetensors"] == TABLEFORMER_SHA256
    assert all(files[name] == digest for name, digest in RAPIDOCR_FILES.items())
    requirements = (ROOT / "docling_requirements.lock").read_text()
    assert "docling==2.155.0" in requirements and "rapidocr==3.10.0" in requirements and "torch==" in requirements
    assert default_config().table_mode == "accurate" and default_config().table_cell_matching and default_config().num_threads == 4
    assert default_config().ocr == "rapidocr_torch" and default_config().ocr_lang == ("iso:en",)
    assert default_config().for_pdf().ocr == "off"


def test_units_of_a_fixture():
    assert dc.expected_units("BRL million") == ("BRL", "million", ())
    assert dc.expected_units("thousand tonnes") == (None, "thousand", ("tonnes",))
    assert dc.expected_units("percent") == (None, None, ()) and dc.expected_units("basis points") == (None, None, ())


def test_unit_scope_prefers_the_rows_own_unit():
    assert dc.unit_scope({"row_label": "Net Revenue (US$ billions)", "corner_text": "(In NT$ billions)", "section": ()}) == "Net Revenue (US$ billions)"
    assert dc.unit_scope({"row_label": "Net Revenue", "corner_text": "(In NT$ billions)", "section": ()}) == "(In NT$ billions)"
    assert dc.unit_scope({"row_label": "Income", "corner_text": "RS Million", "section": ["Group"]}) == "Group RS Million"


def test_the_cell_a_point_falls_in_is_the_smallest_body_cell():
    cells = [{"bbox": [0, 0, 100, 100], "is_header": False, "text": "wide"}, {"bbox": [10, 10, 30, 30], "is_header": False, "text": "small"},
             {"bbox": [10, 10, 30, 30], "is_header": True, "text": "header"}]
    assert dc._inside(cells, 20, 20)["text"] == "small" and dc._inside(cells, 90, 90)["text"] == "wide" and dc._inside(cells, 200, 5) is None


LAYOUT = ("<｜ref｜>table<｜/ref｜><｜box｜>[[0,0,999,999]]<｜/box｜> <table><tr><td></td><td>Q1</td><td>Q2</td></tr>"
          "<tr><td colspan=\"3\">Ford Blue Segment</td></tr><tr><td>EBIT ($M)</td><td>1,540</td><td>1,392</td></tr>"
          "<tr><td colspan=\"3\">Ford Pro Segment</td></tr><tr><td>EBIT ($M)</td><td>1,985</td><td>1,665</td></tr></table>")


def test_deepseek_cell_location_uses_row_label_section_and_the_nearest_figure():
    tables = deepseek_tables(LAYOUT)
    assert tables[0][2] == ["EBIT ($M)", "1,540", "1,392"]
    found = locate_deepseek_cell(tables, "Ford Pro Segment, EBIT ($M)", "1,665")
    assert found["text"] == "1,665" and found["row"] == 4
    near = locate_deepseek_cell(tables, "Ford Blue Segment, EBIT ($M)", "1,392")
    assert near["text"] == "1,392" and near["row"] == 2
    misread = locate_deepseek_cell(tables, "Ford Blue Segment, EBIT ($M)", "1,382")      # digits differ by one: still its cell
    assert misread["text"] == "1,392"
    assert locate_deepseek_cell(tables, "Wholly unknown row", "5") is None


def test_the_current_agreement_replay_holds_a_figure_one_model_alone_read():
    page = {"id": "x", "deepseek_rich_layout_recognition": {"pages": [{"text": LAYOUT}]},
            "rapidocr_x2": {"words": [[10, 10, 40, 20, "EBIT"], [50, 10, 90, 20, "1,540"], [100, 10, 140, 20, "1,382"]]}}
    replay = replay_page(page, (200, 100))
    assert current_status(replay, {"text": "1,540"}) == ("accepted", None)
    status, why = current_status(replay, {"text": "1,392"})
    assert status == "held" and "one OCR model" in why                                  # RapidOCR read 1,382: not confirmed
    assert current_status(replay, None)[0] == "held"


def test_a_recognized_line_wider_than_the_cell_is_not_that_cells_reading():
    words = [(505, 248, 695, 264, "58,57463,972 55,82857,369"), (551, 250, 560, 262, "9")]
    assert words_in(words, (550.0, 247.0, 598.8, 264.2)) == "9"
    assert words_in([(551, 250, 590, 262, "63,972")], (550.0, 247.0, 598.8, 264.2)) == "63,972"


def test_the_trimmed_recorded_run_loads_without_the_full_artifact():
    pages = load_artifact(ROOT / "docling_cells.recorded.json")
    assert set(dc.load_fixtures()["exhibits"]) <= set(pages) and len(pages) == 10 and all(p["rapidocr_x2"]["words"] for p in pages.values())
    with pytest.raises(ValueError):
        bad = ROOT.parent / "tests" / "fixtures" / "evidence_v2" / "valid_page_ocr.json"
        load_artifact(bad)                                                             # not the recorded artifact (and not even a run)


def test_the_cell_level_replay_reproduces_the_recorded_counts_offline():
    """The committed Docling capture of the six exhibits and the trimmed recorded OCR run give the 2026-12-01 counts."""
    fx = dc.load_fixtures()
    captures = json.loads((ROOT / "docling_cells.captures.json").read_text())
    report = dc.score(fx, captures, load_artifact(ROOT / "docling_cells.recorded.json"))
    s = report["summary"]
    assert (s["current_accepted"], s["docling_amounts_read"], s["held_amounts_read"], s["additional_verified"], s["combined"]) == (18, 22, 5, 0, 18)
    assert s["replay_differs_from_recorded"] == [] and len(report["range_controls"]) == 1
    cells = {c["id"]: c for c in report["cells"]}
    assert cells["ABEV-007-margin"]["docling_cell_text"] == "+6.9% -30 BPS" and not cells["ABEV-007-margin"]["docling_amount_read_correctly"]
    assert "unit_unverified" in cells["BBD-003-tax-3Q25"]["full_verification"]["reasons"]
    assert "digits_disagree" in cells["ASX-image015-opinc-ex-Q2"]["full_verification"]["reasons"]
    assert "period_header_unreadable" in cells["RIO-results024-hamersley-Q4"]["full_verification"]["reasons"]
    assert "not_scalar" in cells["ABEV-007-margin"]["full_verification"]["reasons"]
    assert [r["match"] for r in dc.reproduction_table(s, None)] == [True] * 5


def test_corroboration_never_counts_a_merged_cell_in_the_scalar_variant():
    cells = [{"text": "+6.9% -30 BPS", "is_header": False}, {"text": "1,392", "is_header": False}, {"text": "Q3 2026", "is_header": True}]
    assert dc.corroborating_texts(cells, "scalar_body") == ["1,392"]
    assert dc.corroborating_texts(cells, "body") == ["+6.9% -30 BPS", "1,392"] and len(dc.corroborating_texts(cells, "all")) == 3
