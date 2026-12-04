"""The cross-provider difference classes (evals/docling_benchmark.py classify_differences): text, context, structure, coordinates."""
from kpi_extractor.evals import docling_benchmark as db


def cell(span, text, header, x=0.0, row="Row"):
    return {"table": 0, "span": span, "text": text, "row_label": row, "section": [], "column_header": header, "bbox": [x, 0.0, x + 10, 10.0]}


def run(cells):
    return {"evidence": {"img": cells}}


def test_a_misread_header_makes_one_text_difference_and_one_context_difference_per_cell_below_it():
    a = run([cell([0, 1, 1, 2], "Q1/2025 112", []), cell([1, 2, 1, 2], "5", ["Q1/2025 112"]), cell([2, 3, 1, 2], "6", ["Q1/2025 112"])])
    b = run([cell([0, 1, 1, 2], "Q1/2025 152", []), cell([1, 2, 1, 2], "5", ["Q1/2025 152"]), cell([2, 3, 1, 2], "6", ["Q1/2025 152"], x=1.5)])
    r = db.classify_differences(a, b)
    assert (r["text_cells"], r["context_cells"], r["differing_cells"], r["structure"]) == (1, 2, 3, [])
    assert r["context_headers"] == [{"image": "img", "a": ["Q1/2025 112"], "b": ["Q1/2025 152"]}]
    assert r["coordinates"] == {"cells_off": 1, "over_1px": 1, "over_tolerance": 0, "max_px": 1.5}


def test_structure_and_coordinates_beyond_the_tolerance_are_counted():
    a = run([cell([0, 1, 0, 1], "1", []), cell([1, 2, 0, 1], "2", [])])
    b = run([cell([0, 1, 0, 1], "1", [], x=3.0)])
    r = db.classify_differences(a, b)
    assert r["structure"] == [{"image": "img", "cell": [1, 2, 0, 1], "only_in": "a"}] and r["coordinates"]["over_tolerance"] == 1 and r["differing_cells"] == 0
