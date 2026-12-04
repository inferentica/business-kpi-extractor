"""Targeted recovery (evals/recovery.py): the hard rules, with fake rereads (no OCR, no Docling)."""
import json
from pathlib import Path

import pytest

from kpi_extractor.evals import docling_gates, recovery
from kpi_extractor.evals.docling_cells import load_fixtures
from kpi_extractor.evals.docling_gates import CellCase, Reading, verdict
from kpi_extractor.evals.docling_replay import load_artifact, replay_page

ROOT = Path(__file__).resolve().parents[2] / "evals"


def _cell(text, **kw):
    base = {"text": text, "bbox": [100, 100, 150, 120], "is_header": False, "row_label": "Operating income excl. PPA", "section": [], "column_header": ["Q2 / 2026"],
            "corner_text": "(NT$ thousand)", "missing": [], "row_start": 5, "row_end": 6, "col_start": 7, "col_end": 8}
    base.update(kw)
    return base


def _case(deepseek="21,932,490", docling="21,932,480", rapid=None, **kw):
    readings = [Reading("deepseek", "deepseek-layout", deepseek), Reading("docling", "docling", docling)]
    if rapid is not None:
        readings.append(Reading("rapidocr", "rapidocr-x2", rapid))
    base = dict(readings=tuple(readings), column_header=("Q2 / 2026",), unit_text="(NT$ thousand)", expected_period="Q2 2026", expected_currency="TWD",
                expected_scale="thousand", scalar_cell=docling)
    base.update(kw)
    return CellCase(**base)


def test_automatic_acceptance_is_disabled():
    assert recovery.AUTOMATIC_ACCEPTANCE is False
    assert recovery.summarize([])["automatic_acceptance"] is False


def test_a_crop_read_by_the_same_family_never_makes_two_families():
    case = _case(deepseek=None, docling="21,932,480")
    again, _ = recovery.recover_digits(case, _cell("21,932,480"), b"image", lambda image, box: "21,932,480")
    assert not verdict(again).verified and "single_family" in verdict(again).reasons      # Docling's and the crop's RapidOCR count once


def test_a_conflict_is_not_resolved_by_a_second_reading_of_one_family_or_by_plausibility():
    case = _case(deepseek="21,932,490", docling="21,932,480")
    again, notes = recovery.recover_digits(case, _cell("21,932,480"), b"image", lambda image, box: "21,932,480")
    result = verdict(again)
    assert not result.verified and "digits_disagree" in result.reasons and result.figure is None   # two RapidOCR readings against DeepSeek's one: no vote
    worse, _ = recovery.recover_digits(case, _cell("21,932,480"), b"image", lambda image, box: "21,932,490")
    assert not verdict(worse).verified                                                              # even a reading equal to DeepSeek's does not settle it


def test_a_recovery_reading_that_disagrees_with_its_own_family_holds_a_verified_figure():
    clean = _case(deepseek="21,932,480", docling="21,932,480", header=None) if False else _case(deepseek="21,932,480", docling="21,932,480")
    assert verdict(clean).verified
    again, _ = recovery.recover_digits(clean, _cell("21,932,480"), b"image", lambda image, box: "21,932,489")
    assert not verdict(again).verified


def test_a_header_reading_that_cannot_be_read_holds_even_when_another_reading_is_clean():
    case = _case(deepseek="21,932,480", docling="21,932,480", column_header=("Q2/20261 182",))
    assert "period_header_unreadable" in verdict(case).reasons
    again, _ = recovery.recover_period(case, _cell("21,932,480"), {"cells": [_cell("Q2 / 2026", is_header=True, bbox=[100, 80, 150, 98])]}, b"image",
                                       lambda image, box: "Q2 / 2026", ("Q2/ 2026",))
    assert "period_header_unreadable" in verdict(again).reasons          # the garbled reading stays a reading: never chosen away
    ok = _case(deepseek="21,932,480", docling="21,932,480")
    more, _ = recovery.recover_period(ok, _cell("21,932,480"), {"cells": [_cell("Q2 / 2026", is_header=True, bbox=[100, 80, 150, 98])]}, b"image",
                                      lambda image, box: "004 2025", ())
    assert not verdict(more).verified                                    # a reread that names another or no period blocks, it is not ignored


def test_a_missing_unit_is_never_inferred():
    case = _case(deepseek="21,932,480", docling="21,932,480", unit_text="")
    assert "unit_unverified" in verdict(case).reasons
    capture = {"cells": [_cell("Operating", is_header=True, col_start=0, row_start=0, bbox=[5, 5, 40, 15])]}
    again, notes = recovery.recover_unit(case, capture, b"image", lambda image, box: None, None)
    assert "unit_unverified" in verdict(again).reasons and again.unit_text == ""
    wrong, _ = recovery.recover_unit(case, capture, b"image", lambda image, box: "RS Million", "R$ Million")
    assert not verdict(wrong).verified                                    # one reading of the declaration says RS: the unit is held, not "fixed"


def test_boundaries_come_from_word_boxes_and_the_result_is_judged_like_any_figure():
    merged = _cell("+6.9% -30 BPS", bbox=[520, 300, 745, 340], column_header=["EBITDA", "EBITDA MARGIN"], row_label="BRAZIL BEER", corner_text="", col_start=3, col_end=5)
    capture = {"cells": [merged, _cell("EBITDA", is_header=True, bbox=[520, 230, 610, 270], col_start=3, col_end=4, row_start=0, row_end=1),
                         _cell("EBITDA MARGIN", is_header=True, bbox=[640, 230, 745, 270], col_start=4, col_end=5, row_start=0, row_end=1)]}
    words = [(525, 305, 605, 335, "+6.9%"), (630, 305, 735, 335, "-30 BPS")]
    case = CellCase(readings=(Reading("deepseek", "deepseek-layout", "-30 BPS"), Reading("docling", "docling", "+6.9% -30 BPS")), column_header=("EBITDA", "EBITDA MARGIN"),
                    context_text=("BUS PERFORMANCE 9M26",), expected_period="9M26", scalar_cell="+6.9% -30 BPS")
    assert "not_scalar" in verdict(case).reasons
    new, sub, notes = recovery.recover_boundaries(case, merged, capture, words, (681, 320), {"text": "-30 BPS"})
    assert sub["text"] == "-30 BPS" and sub["column_header"] == ["EBITDA MARGIN"]
    assert verdict(new).verified                                          # judged by the same function; acceptance is still disabled
    none, no_sub, _ = recovery.recover_boundaries(case, merged, capture, [(525, 305, 735, 335, "+6.9% -30 BPS")], (681, 320), None)
    assert no_sub is None and "not_scalar" in verdict(none).reasons       # no word box says where the cells divide: nothing is invented


def test_every_recovered_case_goes_through_the_same_verdict_function(monkeypatch):
    calls = []
    real = docling_gates.verdict
    monkeypatch.setattr(recovery, "verdict", lambda case: calls.append(case) or real(case))
    fx = load_fixtures()
    cell = next(c for c in fx["cells"] if c["id"] == "ASX-image015-opinc-ex-Q2")
    captures = json.loads((ROOT / "docling_cells.captures.json").read_text())
    art = load_artifact(ROOT / "docling_cells.recorded.json")
    exhibit = fx["exhibits"][cell["exhibit"]]
    row = recovery.recover_one(cell, exhibit, captures[cell["exhibit"]], replay_page(art[cell["exhibit"]], tuple(exhibit["pixels"])), b"image", lambda image, box: "21,932,480")
    assert len(calls) >= 2 and calls[0] != calls[-1]                      # the baseline and the recovered case, both through verdict()
    assert row["baseline"]["reasons"] and row["remaining_hold"] and not row["newly_verified"] and not row["incorrect_acceptance"]
    assert row["ai_calls"] == 0 and row["cost_cny"] == 0.0


def test_a_verified_figure_is_never_touched():
    fx = load_fixtures()
    cell = next(c for c in fx["cells"] if c["id"] == "F-2026002-blue-Q3")
    captures = json.loads((ROOT / "docling_cells.captures.json").read_text())
    art = load_artifact(ROOT / "docling_cells.recorded.json")
    exhibit = fx["exhibits"][cell["exhibit"]]

    def boom(image, box):
        raise AssertionError("recovery reopened a figure that already passed")
    row = recovery.recover_one(cell, exhibit, captures[cell["exhibit"]], replay_page(art[cell["exhibit"]], tuple(exhibit["pixels"])), b"image", boom)
    assert row["baseline"]["verified"] and row["recovered"]["verified"] and row["notes"] == [] and not row["regression"]


def test_crop_coordinates_convert_back_to_the_original():
    crop = {"x": 400, "y": 200, "width": 600, "height": 300, "scale": 2.0}
    result = recovery.location_check([((100, 40, 140, 60), (450.0, 220.0, 470.0, 230.0)), ((10, 10, 20, 20), (405.0, 205.0, 410.0, 210.0))], crop)
    assert result == {"cells": 2, "max_error_px": 0.0, "within_tolerance": 2}


def test_the_independent_set_is_separate_from_the_diagnostic_one():
    own = json.loads((ROOT / "docling_recovery_examples.json").read_text())
    diagnostic = load_fixtures()
    assert set(own["exhibits"]).isdisjoint(diagnostic["exhibits"]) and len(own["cells"]) == 27
    assert all(c["transcription"] == "self" and c["current_agreement"] is None for c in own["cells"])
    assert {c["id"] for c in own["cells"]}.isdisjoint({c["id"] for c in diagnostic["cells"]})
