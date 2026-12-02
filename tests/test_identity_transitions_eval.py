from collections import Counter
from decimal import Decimal

import pytest

from kpi_extractor.evals.identity_transitions import (
    DEFAULT_DATASET, baseline, export_inputs, load_dataset, sample_delta, score,
)


def test_archived_baseline_replays_and_excludes_pending_cases():
    dataset = load_dataset(DEFAULT_DATASET)
    assert baseline(dataset)["historical_outcomes"] == {
        "CORRECT_CONTINUE": 14, "CORRECT_SEPARATE": 14, "FALSE_MERGE": 11, "FALSE_SPLIT": 4,
    }
    assert all(case["evidence"] is not None for case in dataset["cases"])
    assert len(export_inputs(dataset)["cases"]) == 43
    dataset["cases"][0]["evidence"] = None
    exported = export_inputs(dataset)
    ready_ids = {case["id"] for case in dataset["cases"] if case["evidence"] is not None}
    assert {case["id"] for case in exported["cases"]} == ready_ids
    assert all("reference" not in case and "historical" not in case for case in exported["cases"])


def test_replay_normalizes_units_and_exposes_historical_disagreement():
    dataset = load_dataset(DEFAULT_DATASET)
    cases = {case["id"]: case for case in dataset["cases"]}
    pair = cases["ADBE-dm-round"]["evidence"]["overlaps"][0]
    assert sample_delta(pair).quantize(Decimal("0.001")) == Decimal("0.000")
    report = {case["id"]: case for case in baseline(dataset)["cases"]}
    assert report["META-other-rl"]["source_backed_max_delta_pct"] == "81.017"


def test_score_distinguishes_linking_errors_from_uncertainty():
    dataset = load_dataset(DEFAULT_DATASET)
    predictions = {
        case["id"]: case["evidence"]["reference"]["relationship"]
        for case in dataset["cases"] if case["evidence"] is not None
    }
    predictions.update({"BABA-gcec-ebita": "SAME", "GOOGL-other-rename": "REDEFINED", "META-other-rl": "UNCERTAIN"})
    payload = {"dataset_version": dataset["dataset_version"], "predictions": predictions}
    result = score(dataset, payload)
    assert Counter(result["outcomes"]) == {
        "FALSE_MERGE": 1, "FALSE_SPLIT": 1, "ABSTAINED": 1, "CORRECT_CONTINUITY": len(predictions) - 3,
    }
    assert result["exact_relationship_matches"] == len(predictions) - 3
    predictions.pop("META-other-rl")
    with pytest.raises(ValueError, match="one valid relationship"):
        score(dataset, payload)
