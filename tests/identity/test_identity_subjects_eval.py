"""Subject-aware inputs and scoring: one question per subject, both scorings side by side, the versioned dev
expectations keep every original reference. Documents are SYNTHETIC."""
from __future__ import annotations

import json
from pathlib import Path

from kpi_extractor.evals import identity_model_eval as ime
from kpi_extractor.evals.identity_resolve import expand_subjects, holdout_inputs
from kpi_extractor.evals.identity_subjects import outcome, run, summarize

ROOT = Path(__file__).resolve().parents[2]
MOVE = "In the first quarter, we moved our Gadgets business from our Tools segment into our Widgets segment."


def write_doc(root: Path, accession: str, name: str, *paragraphs: str) -> None:
    folder = root / "0000000001" / accession
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text("<html><body>" + "".join(f"<p>{p}</p>" for p in paragraphs) + "</body></html>")


def subject_case() -> dict:
    return {"id": "H3-opaque-1", "ticker": "SYN", "cik": "0000000001", "kind": "identity",
            "documents": [["0000000001-26-000001", "doc.htm"]], "effective_from": "2026 Q1",
            "subjects": [{"subject": "widgets segment", "old_label": "Widgets", "new_label": "Widgets"},
                         {"subject": "gadgets business", "old_label": "Gadgets", "new_label": "Gadgets"},
                         {"subject": "ended line", "old_label": "Tools", "new_label": None}]}


def test_the_subject_shape_is_one_question_per_subject():
    expanded = expand_subjects([subject_case()])
    assert [c["id"] for c in expanded] == ["H3-opaque-1#1", "H3-opaque-1#2", "H3-opaque-1#3"]
    assert [c["old_label"] for c in expanded] == ["Widgets", "Gadgets", "Tools"] and expanded[2]["new_label"] == ""
    assert expand_subjects([{"id": "x", "old_label": "A"}]) == [{"id": "x", "old_label": "A"}]


def test_the_adapter_predicts_and_scores_each_subject_and_never_sends_the_case_id(tmp_path):
    write_doc(tmp_path, "0000000001-26-000001", "doc.htm", MOVE)
    inputs, sources, missing = holdout_inputs([subject_case()], tmp_path)
    assert not missing
    transport = ime.FakeTransport(lambda body: ime.fake_reply(json.dumps({"type": "UNCERTAIN", "quotations": []})))
    client = ime.Client(transport, ime.Limits(), ime.Pricing(), None, "m", "high", False)
    result = ime.run(inputs, sources, "B", client, "run1")
    assert result["predictions"] == {"H3-opaque-1#1": "REDEFINED", "H3-opaque-1#2": "RECLASSIFIED",
                                     "H3-opaque-1#3": "UNCERTAIN"}
    assert "H3-opaque" not in json.dumps(transport.requests) and "ended line" not in json.dumps(transport.requests)
    report = ime.report(result, {"H3-opaque-1#1": "REDEFINED", "H3-opaque-1#2": "RECLASSIFIED", "H3-opaque-1#3": "UNCERTAIN"})
    assert report["exact_type_accuracy"] == {"exact": 2, "decided": 2, "rate": 1.0}
    assert report["unsupported_accepted"] == 0 and report["false_merges"] == 0 and report["unresolved"] == 1


def test_a_decision_on_an_uncertain_reference_is_unsupported_not_a_merge():
    result = {"cases": [{"id": "a", "final": "SAME", "proposed": "SAME", "deterministic": "UNCERTAIN", "called": True,
                         "validator_outcome": "decided", "validator_type": "SAME", "final_by": "model_assisted"}]}
    scored = ime.metrics(result, {"a": "UNCERTAIN"})
    assert scored["unsupported_accepted"] == 1 and scored["unsupported_proposals"] == 1 and "false_merges" not in scored
    assert outcome("UNCERTAIN", "SAME") == "UNSUPPORTED_RESOLUTION" and outcome("REDEFINED", "SAME") == "FALSE_MERGE"
    assert outcome("SAME", "SPLIT") == "FALSE_SPLIT" and outcome("RECLASSIFIED", "REDEFINED") == "CONTINUITY_OTHER_TYPE"


def test_both_scorings_are_reported_and_the_original_reference_is_never_replaced(tmp_path):
    write_doc(tmp_path, "0000000001-26-000001", "doc.htm", MOVE)
    case = {"id": "c1", "documents": [["0000000001-26-000001", "doc.htm"]], "old_label": "Widgets", "new_label": "Widgets"}
    inputs, sources, _ = holdout_inputs([case], tmp_path)
    expectations = {"cases": {"c1": {"subjects": [
        {"subject": "Widgets segment", "subject_kind": "metric", "question": "case", "reference": "REDEFINED",
         "origin": "clarified", "original_reference": "RECLASSIFIED"},
        {"subject": "Gadgets", "subject_kind": "entity", "old_label": "Gadgets", "new_label": "Gadgets",
         "reference": "RECLASSIFIED", "origin": "added"}]}}}
    result = run(inputs, sources, {"c1": "RECLASSIFIED"}, expectations)
    assert result["original_label"]["rows"] == [["c1", "RECLASSIFIED", "REDEFINED", "CONTINUITY_OTHER_TYPE"]]
    assert [r[3] for r in result["subject_aware"]["rows"]] == ["EXACT", "EXACT"]
    assert summarize([])["scored"] == 0


def test_the_versioned_dev_expectations_keep_the_base_and_justify_every_subject():
    base = json.loads((ROOT / "evals" / "identity_transitions.json").read_text())
    subjects = json.loads((ROOT / "evals" / "identity_transitions_subjects.json").read_text())
    assert base["dataset_version"] == "0.2.0" and subjects["version"] == "0.3.0"
    assert subjects["base"]["version"] == "0.2.0" and subjects["changelog"][0]["version"] == "0.3.0"
    references = {c["id"]: c["evidence"]["reference"]["relationship"] for c in base["cases"] if c["evidence"]}
    for case_id, case in subjects["cases"].items():
        first = case[0] if isinstance(case, list) else case
        listed = case if isinstance(case, list) else case["subjects"]
        assert all(s["justification"].strip() and s["origin"] in ("original", "clarified", "added") for s in listed)
        for s in listed:
            if s.get("question") == "case" and s["origin"] == "original":
                assert s["reference"] == references[case_id]          # an original stays as it was
            if s["origin"] == "clarified":
                assert s.get("original_reference")                    # a changed expectation names what it changes
