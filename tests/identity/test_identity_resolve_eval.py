"""The benchmark runner over SYNTHETIC exported inputs and documents (written to a temporary source cache): it reads the
documents, resolves each case and writes strict and typed predictions the identity_transitions scorer accepts."""
from __future__ import annotations

from kpi_extractor.evals.identity_resolve import load_sources, run
from kpi_extractor.evals.identity_transitions import RELATIONSHIPS

URL = "https://www.sec.gov/Archives/edgar/data/1/{}/{}"


def write(root, accession: str, name: str, html: str) -> dict:
    folder = root / "1" / accession
    folder.mkdir(parents=True)
    (folder / name).write_text(html)
    return {"accession": accession, "form": "10-K", "document": name, "url": URL.format(accession.replace("-", ""), name)}


def test_the_runner_resolves_cases_from_the_cache_and_names_missing_sources(tmp_path):
    old = write(tmp_path, "0000000001-25-000001", "old.htm", "<p>The Widgets segment includes widget hardware.</p>")
    new = write(tmp_path, "0000000001-26-000001", "new.htm",
                "<p>The Company renamed the segment formerly known as Widgets to Devices; name change only.</p>")
    pair = {"period": "2025-FY", "unit": "USD", "line": "Widgets",
            "old": {"printed_value": "1,000", "scale": 1000000, "location": {"source": "old", "row": "Widgets", "column": "2025"}},
            "new": {"printed_value": "1,000", "scale": 1000000, "location": {"source": "new", "row": "Devices", "column": "2025"}}}
    inputs = {"dataset_version": "0.0.1-synthetic",
              "sources": {"old": old, "new": new, "gone": {**old, "accession": "0000000001-24-000001"}},
              "cases": [{"id": "rename", "symbol": "FIX", "old_label": "Widgets", "new_label": "Devices",
                         "source_ids": ["old", "new"], "overlaps": [pair]},
                        {"id": "silent", "symbol": "FIX", "old_label": "Gadgets", "new_label": "Gadgets",
                         "source_ids": ["old", "gone"], "overlaps": [{**pair, "new": {**pair["new"], "location": {
                             "source": "gone", "row": "Gadgets", "column": "2025"}}}]}]}
    sources, missing, fetched = load_sources(inputs, tmp_path)
    assert (sorted(sources), missing, fetched) == (["new", "old"], ["gone"], 0)
    result = run(inputs, sources, missing)
    assert result["predictions"] == {"rename": "RENAMED", "silent": "UNCERTAIN"}
    assert set(result["typed"].values()) <= RELATIONSHIPS
    assert result["summary"]["deterministic_decisions"] == 1 and result["summary"]["decision_quotes_reopened"] == 1
    assert result["details"][1]["missing_sources"] == ["gone"]


def test_the_frozen_holdout_shape_is_read_from_the_cache_by_accession_and_file(tmp_path):
    from kpi_extractor.evals.identity_resolve import holdout_inputs
    write(tmp_path, "0000000001-26-000002", "q.htm", "<p>The Company renamed the segment formerly known as A to B.</p>")
    cases = [{"id": "h1", "ticker": "FIX", "kind": "identity", "old_label": "A; C", "new_label": "B",
              "documents": [["0000000001-26-000002", "q.htm"], ["0000000001-26-000003", "gone.htm"]]}]
    inputs, sources, missing = holdout_inputs(cases, tmp_path)
    assert list(sources) == ["0000000001-26-000002/q.htm"] and missing == ["0000000001-26-000003/gone.htm"]
    assert inputs["cases"][0]["old_label"] == "A / C" and inputs["cases"][0]["overlaps"] == []
