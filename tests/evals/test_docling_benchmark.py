"""The compute benchmark's pure parts (evals/docling_benchmark.py): assembling a result and comparing two providers."""
from kpi_extractor.evals import docling_benchmark as db


def _doc(texts):
    cells = [{"bbox": {"l": 10 * i, "t": 10, "r": 10 * i + 8, "b": 18, "coord_origin": "TOPLEFT"}, "row_span": 1, "col_span": 1, "start_row_offset_idx": 0, "end_row_offset_idx": 1,
              "start_col_offset_idx": i, "end_col_offset_idx": i + 1, "text": t, "column_header": False, "row_header": False, "row_section": False} for i, t in enumerate(texts)]
    return {"document": {"pages": {"1": {"size": {"width": 100.0, "height": 50.0}}}, "texts": [], "tables": [{"prov": [{"page_no": 1}], "data": {"table_cells": cells}}]}, "image_size": [200, 100]}


def _result(texts, shift=0.0):
    out = db.assemble({"items": [{"input": "a.jpg", "pass": 0, "convert_seconds": 12.0}, {"input": "a.jpg", "pass": 1, "convert_seconds": 10.0}], "peak_rss_bytes": 1 << 31,
                       "setup_seconds": 5.0, "model_load_seconds": 7.0, "devices": {"stages": {"layout": {"cpu": 3}}}}, {"a": _doc(texts)}, 30.0, {"platform": "test"})
    for cell in out["evidence"]["a"]:
        cell["bbox"][0] += shift
    return out


def test_a_result_holds_cold_and_warm_timing_memory_devices_and_evidence():
    r = _result(["1,574", "(1,734)"])
    assert r["timing"]["cold_pass_seconds"] == 12.0 and r["timing"]["warm_pass_seconds"] == 10.0 and r["timing"]["warm_throughput_images_per_min"] == 6.0
    assert r["timing"]["model_load_seconds"] == 7.0 and r["peak_rss_bytes"] == 1 << 31 and r["gpu"]["stages"] == {"layout": {"cpu": 3}}
    assert r["per_image"]["a"]["cells"] == 2 and r["evidence"]["a"][0]["bbox"] == [0.0, 20.0, 16.0, 36.0]       # pt -> px (x2)


def test_two_providers_agree_on_text_and_structure_or_the_difference_is_listed():
    same = db.compare(_result(["1,574", "(1,734)"]), _result(["1,574", "(1,734)"], shift=1.5))
    assert same["identical_text_and_structure"] == 1 and same["identical_within_tolerance"] == 1 and same["max_bbox_diff_px"] == 1.5
    off = db.compare(_result(["1,574", "(1,734)"]), _result(["1.574", "(1,734)"], shift=5))
    assert off["identical_text_and_structure"] == 0 and off["differences"][0]["field"] == "text" and off["differences"][0]["a"] == "1,574"
    assert off["identical_within_tolerance"] == 0


def test_the_benchmark_job_asks_for_two_passes_and_the_pinned_configuration(tmp_path):
    from pathlib import Path

    from kpi_extractor.readers.docling import default_config

    job = db.build_job({"x": Path("x.jpg")}, tmp_path, Path("models"), default_config())
    assert job["passes"] == 2 and job["preload"] and job["config"]["table_mode"] == "accurate" and job["config"]["device"] == "cpu"
    assert job["batch"][0]["media"] == "image" and job["config"]["ocr_lang"] == ["iso:en"]
