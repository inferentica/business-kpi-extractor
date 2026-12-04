"""The Docling adapter without Docling: structure parsing, bounds, failures, cache keys, evidence shape."""
import subprocess
import sys

import pytest

from kpi_extractor.evidence import ModelRef, evidence_problem, sha256_hex
from kpi_extractor.readers.docling import (DoclingAdapter, DoclingConfig, DoclingFailure, DoclingLimits, DoclingPage,
                                           DoclingRequest, cell_evidence, default_config)
from kpi_extractor.readers.docling.cache import ResultCache, cache_key
from kpi_extractor.readers.docling.structure import MalformedOutput, parse_cells


def _cell(r, c, text, *, header=False, row_header=False, section=False, rs=1, cs=1, box=(0, 0, 10, 10)):
    left, top, right, bottom = box
    return {"bbox": {"l": left, "t": top, "r": right, "b": bottom, "coord_origin": "TOPLEFT"}, "row_span": rs, "col_span": cs,
            "start_row_offset_idx": r, "end_row_offset_idx": r + rs, "start_col_offset_idx": c, "end_col_offset_idx": c + cs,
            "text": text, "column_header": header, "row_header": row_header, "row_section": section}


def _document():
    """A Docling export of a 494.4 x 699.6 pt page (a 824 x 1166 px picture at 120 dpi): a unit corner, a two-level
    header, a section row, two figure rows and one merged cell."""
    cells = [_cell(0, 1, "Third Quarter", header=True, cs=2, box=(100, 10, 140, 20)),
             _cell(1, 0, "R$ Million", box=(10, 22, 40, 30)),
             _cell(1, 1, "2025", header=True, box=(100, 22, 118, 30)), _cell(1, 2, "2026", header=True, box=(122, 22, 140, 30)),
             _cell(2, 0, "Ford Blue Segment", section=True, cs=3, box=(10, 34, 140, 42)),
             _cell(3, 0, "EBIT ($M)", row_header=True, box=(10, 46, 50, 54)),
             _cell(3, 1, "1,540", box=(100, 46, 118, 54)), _cell(3, 2, "1,392", box=(122, 46, 140, 54)),
             _cell(4, 0, "Margin", row_header=True, box=(10, 58, 50, 66)), _cell(4, 1, "+6.9% -30 BPS", cs=2, box=(100, 58, 140, 66))]
    return {"pages": {"1": {"size": {"width": 494.4, "height": 699.6}, "page_no": 1}}, "texts": [
        {"label": "section_header", "text": "Business Segment Highlights"}, {"label": "text", "text": "body"}],
        "tables": [{"prov": [{"page_no": 1}], "data": {"table_cells": cells}}]}


def test_cells_come_back_in_original_pixels_with_labels_and_header_levels():
    cells, texts, size = parse_cells(_document(), image_size=(824, 1166))
    by = {(c.row_start, c.col_start): c for c in cells}
    assert size == {"width": 824, "height": 1166} and texts == ["Business Segment Highlights"]
    figure = by[(3, 2)]
    assert figure.text == "1,392" and figure.row_label == "EBIT ($M)" and figure.section == ("Ford Blue Segment",)
    assert figure.column_header == ("Third Quarter", "2026")          # every header level, top first
    assert figure.corner_text == "R$ Million" and figure.missing == ()
    assert figure.bbox == pytest.approx((122 * 824 / 494.4, 46 * 824 / 494.4, 140 * 824 / 494.4, 54 * 824 / 494.4), abs=0.02)
    merged = by[(4, 1)]
    assert merged.merged and merged.text == "+6.9% -30 BPS"          # reported as printed; judging it is not this reader's job
    assert by[(0, 1)].is_header and by[(1, 0)].column_header == ()


def test_a_crop_converts_back_to_the_original_page():
    crop = {"x": 400, "y": 200, "width": 412, "height": 583, "scale": 2.0}   # the crop was enlarged 2x
    cells, _, size = parse_cells(_document(), image_size=(1648, 2332), crop=crop)
    figure = next(c for c in cells if c.text == "1,392")
    # crop pixels = pt * (1648 / 494.4); back to the original: x = 400 + crop_x / 2
    assert figure.bbox[0] == pytest.approx(400 + 122 * 1648 / 494.4 / 2, abs=0.02)
    assert figure.bbox[1] == pytest.approx(200 + 46 * 1648 / 494.4 / 2, abs=0.02)
    assert size == {"width": 812, "height": 783}


def test_missing_fields_are_reported_not_invented():
    doc = _document()
    doc["tables"][0]["data"]["table_cells"] = [_cell(0, 0, "7", box=(0, 0, 5, 5))]
    cell, = parse_cells(doc, image_size=(824, 1166))[0]
    assert set(cell.missing) == {"row_label", "column_header", "unit_text"} and cell.row_label == "" and cell.column_header == ()


def test_malformed_output_is_refused():
    with pytest.raises(MalformedOutput):
        parse_cells({"pages": {}}, image_size=(10, 10))
    with pytest.raises(MalformedOutput):
        parse_cells({"pages": {"1": {"size": {"width": 1, "height": 1}}}, "tables": [{"data": {}}]}, image_size=(10, 10))
    with pytest.raises(MalformedOutput):
        parse_cells(_document(), image_size=None)


class _Runner:
    def __init__(self, outcome=None):
        self.calls, self.outcome = 0, outcome

    def __call__(self, request, config, limits):
        self.calls += 1
        if self.outcome is not None:
            return self.outcome
        return {"output": {"document": _document(), "image_size": [824, 1166]},
                "meta": {"peak_rss_bytes": 1 << 30, "docling_version": "2.155.0", "device_requested": "cpu",
                         "devices": {"stages": {"layout": {"cpu": 3}}}}, "wall_seconds": 12.5}


def _request(**kw):
    return DoclingRequest(source=b"\xff\xd8 picture bytes", media="image", document="x.jpg", **kw)


def _adapter(tmp_path, runner, **limits):
    return DoclingAdapter(limits=DoclingLimits(**limits), cache=ResultCache(tmp_path), runner=runner)


def test_a_read_returns_cells_hashes_and_execution_metadata(tmp_path):
    page = _adapter(tmp_path, _Runner()).read(_request())
    assert isinstance(page, DoclingPage) and len(page.cells) == 10
    assert page.document_sha256 == sha256_hex(b"\xff\xd8 picture bytes")
    assert page.execution.wall_seconds == 12.5 and page.execution.peak_rss_bytes == 1 << 30 and not page.execution.cached
    assert page.execution.gpu_ops == {"stages": {"layout": {"cpu": 3}}} and page.space == "image_pixels" and page.origin == "top_left"


@pytest.mark.parametrize("reason", ["timeout", "unavailable", "unreadable", "malformed"])
def test_a_failure_is_a_result_not_an_exception(tmp_path, reason):
    runner = _Runner(DoclingFailure(reason, "x"))
    result = _adapter(tmp_path, runner).read(_request())
    assert isinstance(result, DoclingFailure) and result.reason == reason and runner.calls == 1   # retries default to 0
    assert list(tmp_path.glob("*.json")) == []                                                     # a failure is never cached


def test_retries_only_when_asked(tmp_path):
    runner = _Runner(DoclingFailure("unavailable", "x"))
    _adapter(tmp_path, runner, retries=2).read(_request())
    assert runner.calls == 3


def test_malformed_worker_output_is_a_failure(tmp_path):
    bad = {"output": {"document": {"pages": {}, "tables": []}, "image_size": [10, 10]}, "meta": {}, "wall_seconds": 1.0}
    result = _adapter(tmp_path, _Runner(bad)).read(_request())
    assert isinstance(result, DoclingFailure) and result.reason == "malformed"


def test_pages_bound_and_bad_requests_never_start_a_worker(tmp_path):
    runner = _Runner()
    adapter = _adapter(tmp_path, runner, max_pages=2)
    assert adapter.read(DoclingRequest(b"%PDF", "pdf", "r.pdf", pages=(1, 2, 3))).reason == "limit"
    assert adapter.read(DoclingRequest(b"", "image", "x.jpg")).reason == "unreadable"
    assert adapter.read(DoclingRequest(b"x", "docx", "x.docx")).reason == "unreadable"
    assert adapter.read(DoclingRequest(b"x", "image", "x.jpg", pages=(2,))).reason == "unreadable"
    assert adapter.read(DoclingRequest(b"x", "image", "x.jpg", crop={"x": 0, "y": 0, "width": 5, "height": 5, "scale": 1})).reason == "unreadable"
    assert runner.calls == 0


def test_a_cached_result_replays_and_a_changed_key_misses(tmp_path):
    runner = _Runner()
    adapter = _adapter(tmp_path, runner)
    first, second = adapter.read(_request()), adapter.read(_request())
    assert runner.calls == 1 and second.execution.cached and [c.text for c in second.cells] == [c.text for c in first.cells]
    adapter.read(DoclingRequest(b"other bytes", "image", "x.jpg"))
    assert runner.calls == 2                                                                        # another source
    other = DoclingAdapter(config=DoclingConfig(num_threads=2), cache=ResultCache(tmp_path), runner=runner)
    other.read(_request())
    assert runner.calls == 3                                                                        # another configuration


def test_cache_key_changes_with_every_part():
    base = default_config()
    key = cache_key("a" * 64, (1,), base)
    assert key == cache_key("a" * 64, (1,), base)
    assert key != cache_key("b" * 64, (1,), base)                                                   # source hash
    assert key != cache_key("a" * 64, (2,), base)                                                   # page
    assert key != cache_key("a" * 64, (1,), DoclingConfig(docling_version="2.156.0"))               # Docling version
    assert key != cache_key("a" * 64, (1,), DoclingConfig(models=(ModelRef("m", "r2", "read"),)))   # model revisions
    assert key != cache_key("a" * 64, (1,), DoclingConfig(table_mode="fast"))                       # configuration
    assert key != cache_key("a" * 64, (1,), base, {"x": 1, "y": 2, "width": 3, "height": 4, "scale": 1})   # crop
    assert key == cache_key("a" * 64, (1,), DoclingConfig(device="cuda"))                           # the device is not a setting


def test_a_corrupt_cache_entry_is_a_miss(tmp_path):
    runner = _Runner()
    adapter = _adapter(tmp_path, runner)
    adapter.read(_request())
    for entry in tmp_path.glob("*.json"):
        entry.write_text("{not json")
    adapter.read(_request())
    assert runner.calls == 2


def test_the_worker_is_killed_at_the_wall_time_limit(tmp_path):
    """A real subprocess that never finishes: the adapter returns a timeout failure and leaves nothing running."""
    slow = tmp_path / "slow.py"
    slow.write_text("import sys, time\ntime.sleep(60)\n")
    wrapper = tmp_path / "python-slow"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {slow}\n")
    wrapper.chmod(0o755)
    adapter = DoclingAdapter(limits=DoclingLimits(wall_seconds=1), python=str(wrapper), cache=ResultCache(tmp_path / "c"),
                             artifacts_path=tmp_path)
    result = adapter.read(_request())
    assert isinstance(result, DoclingFailure) and result.reason == "timeout"


def test_a_missing_interpreter_or_model_cache_is_unavailable(tmp_path):
    adapter = DoclingAdapter(python=str(tmp_path / "no-such-python"), cache=ResultCache(tmp_path / "c"), artifacts_path=tmp_path)
    assert adapter.read(_request()).reason == "unavailable"
    empty = DoclingAdapter(python=sys.executable, cache=ResultCache(tmp_path / "c2"), artifacts_path=tmp_path)
    result = empty.read(_request())                  # the worker checks the pinned model revisions before it imports Docling
    assert isinstance(result, DoclingFailure) and result.reason == "unavailable" and "revision" in result.detail


def test_docling_is_not_imported_by_the_package_or_the_adapter_paths(tmp_path):
    code = ("import sys\n"
            "from kpi_extractor.readers.docling import *\n"
            "from kpi_extractor.readers.docling import worker, models_check, structure\n"
            "assert 'docling' not in sys.modules and 'torch' not in sys.modules, sorted(m for m in sys.modules if 'docling' in m)\n")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          env={"PYTHONPATH": str(__import__('pathlib').Path(__file__).resolve().parents[2]), "PATH": ""})
    assert done.returncode == 0, done.stderr
    assert "docling" not in sys.modules                                                           # nor by this test run


def test_cell_evidence_is_partial_docling_page_evidence(tmp_path):
    page = _adapter(tmp_path, _Runner()).read(_request())
    cell = next(c for c in page.cells if c.text == "1,392")
    evidence = cell_evidence(page, cell, accession="0000037996-26-000190")
    payload = evidence.payload()
    assert evidence_problem(payload) is None
    assert payload["kind"] == "page" and payload["reader"] == "docling" and payload["completeness"] == "partial"
    assert payload["printed_text"] == "1,392" and payload["document_sha256"] == page.document_sha256 and "verification" not in payload
    assert payload["reader_config"] == page.config_fingerprint and payload["models"] and payload["unit_text"] == "R$ Million"
    locator = payload["locator"]
    assert locator["image"] == "x.jpg" and locator["space"] == "image_pixels" and locator["origin"] == "top_left"
    assert locator["page_size"] == {"width": 824, "height": 1166} and locator["column_header"] == ["Third Quarter", "2026"]
    assert locator["readers"] == [{"reader": "docling", "version": "2.155.0", "family": "rapidocr"}] and locator["crop"] is None
    # it is never claimed reproducible: that needs two agreeing OCR families and a reopening
    assert evidence_problem({**payload, "completeness": "reproducible"}) is not None
    assert evidence_problem({**payload, "models": None, "reader_config": "x"}) is not None


def test_the_adapter_owns_no_publication_storage_or_compute_code():
    import ast
    from pathlib import Path
    folder = Path(__file__).resolve().parents[2] / "kpi_extractor" / "readers" / "docling"
    banned = ("publication", "store", "control", "modal", "compute", "steps", "statements", "owner")
    for path in folder.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            for name in names:
                assert not any(part in banned for part in name.split(".")), f"{path.name} imports {name}"
