"""The six diagnostic exhibits' review candidates exactly as the extractor sends them to the control plane: the committed
submission (tests/fixtures/review_candidates/diagnostic_cases.json) is what its real code produces from the committed Docling
capture and recorded run. The backend (quotiva-co/quotiva supabase/tests/contracts/review-candidates/, a copy of this file)
submits it through the control plane's `review_candidates` operation on a real database and reads it back through Review's
candidates route.

Regenerate after an intended change: UPDATE_REVIEW_CANDIDATES=1 pytest tests/evals/test_review_delivery.py, then copy the file."""
import json
import os
from pathlib import Path

from kpi_extractor.evals import review_demo
from kpi_extractor.evals.docling_cells import load_fixtures
from kpi_extractor.evals.docling_replay import load_artifact

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "tests" / "fixtures" / "review_candidates" / "diagnostic_cases.json"


class Sent:
    run_id = "3f7c0a2e-9b1d-4c5e-8a6f-1234567890ab"      # the backend control tests' run

    def __init__(self):
        self.calls = []

    def call(self, operation, **payload):
        self.calls.append({"operation": operation, **payload})
        return {"result": {"stored": len(payload["candidates"]), "replayed": 0, "conflicts": []}}


def _submissions() -> list[dict]:
    pairs = review_demo.build_with_candidates(load_fixtures(), json.loads((ROOT / "evals" / "docling_cells.captures.json").read_text()),
                                              load_artifact(ROOT / "evals" / "docling_cells.recorded.json"))
    plane = Sent()
    review_demo.deliver(pairs, plane, env={"REVIEW_CANDIDATES_ENABLED": "true"}, log=lambda *_: None)
    return plane.calls


def test_the_diagnostic_submission_is_the_committed_one():
    calls = _submissions()
    assert [c["symbol"] for c in calls] == ["BBD", "ASX", "RIO", "ABEV", "F", "TSM"] and sum(len(c["candidates"]) for c in calls) == 11
    text = json.dumps({"description": "Review candidates for the six diagnostic exhibits (Bradesco, ASE, Rio Tinto, Ambev, Ford, TSMC), "
                                      "built by the extractor's real code from the committed Docling capture and recorded run "
                                      "(tests/evals/test_review_delivery.py); each submission is one review_candidates call",
                       "run_id": Sent.run_id, "submissions": calls}, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    if os.environ.get("UPDATE_REVIEW_CANDIDATES"):
        OUT.write_text(text)
    assert OUT.read_text() == text


def test_every_submitted_candidate_is_unpublished_partial_evidence_with_no_local_path():
    for call in _submissions():
        for c in call["candidates"]:
            assert c["published"] is False and c["evidence"]["completeness"] == "partial" and c["source"]["crop_png"] is None
