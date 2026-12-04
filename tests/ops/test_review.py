"""Delivering review candidates (ops/review.py): the control plane's `review_candidates` operation, off unless its flag is on."""
import ast
import json
from pathlib import Path

import pytest

from kpi_extractor.evals import review_demo
from kpi_extractor.evals.docling_cells import load_fixtures
from kpi_extractor.evals.docling_replay import load_artifact
from kpi_extractor.ops import review
from kpi_extractor.ops.control import ControlError

ROOT = Path(__file__).resolve().parents[2] / "evals"
ON = {"REVIEW_CANDIDATES_ENABLED": "true"}


class Plane:
    """The control plane as the extractor sees it: records every call; `review_candidates` answers like the backend (stored once)."""
    run_id = None

    def __init__(self, locked=(), fail=None):
        self.calls, self.seen, self.locked, self.fail = [], set(), set(locked), fail

    def call(self, operation, **payload):
        self.calls.append((operation, payload))
        if operation == "start":
            return {"runId": "run-1", "symbols": payload["symbols"]}
        if operation == "symbol_state":
            return {"locked": True} if payload["symbol"] in self.locked else {"spec": None}
        if operation == "review_candidates":
            if self.fail:
                raise ControlError(f"review_candidates failed ({self.fail})")
            ids = [c["candidate_id"] for c in payload["candidates"]]
            stored = [i for i in ids if i not in self.seen]
            self.seen.update(ids)
            return {"result": {"stored": len(stored), "replayed": len(ids) - len(stored), "conflicts": []}}
        return {}


def _pairs():
    return review_demo.build_with_candidates(load_fixtures(), json.loads((ROOT / "docling_cells.captures.json").read_text()),
                                             load_artifact(ROOT / "docling_cells.recorded.json"))


def _candidates(symbol):
    return review_demo.by_symbol(_pairs())[symbol]


def test_review_candidates_are_off_unless_the_flag_is_true_or_one():
    assert [review.review_enabled({"REVIEW_CANDIDATES_ENABLED": v}) for v in ("true", "1", "TRUE", "yes", "", "0")] == [True, True, False, False, False, False]
    assert review.review_enabled({}) is False


def test_off_nothing_is_sent():
    plane = Plane()
    answer = review.submit_candidates(plane, "BBD", _candidates("BBD"), env={}, log=lambda *_: None)
    assert answer["status"] == "off" and plane.calls == []


def test_on_a_company_is_sent_as_one_review_candidates_call_and_stored_once():
    plane = Plane()
    first = review.submit_candidates(plane, "BBD", _candidates("BBD"), env=ON)
    again = review.submit_candidates(plane, "BBD", _candidates("BBD"), env=ON)
    assert [(c[0], c[1]["symbol"], len(c[1]["candidates"])) for c in plane.calls] == [("review_candidates", "BBD", 2)] * 2
    assert (first["stored"], first["replayed"]) == (2, 0) and (again["stored"], again["replayed"]) == (0, 2)


def test_a_long_list_goes_in_calls_of_at_most_fifty():
    many = _candidates("BBD") * 60
    assert [len(p["candidates"]) for p in review.review_payload("BBD", many)] == [50, 50, 20]


def test_the_record_is_the_candidate_without_a_local_crop_path():
    candidate = _candidates("BBD")[0]
    object.__setattr__(candidate.source, "crop_png", "/Users/someone/crops/bbd.png")
    record = review.candidate_record(candidate)
    assert record["source"]["crop_png"] is None and set(record) == review.FIELDS and record["published"] is False
    assert record["source"]["document_sha256"] and record["provenance"]["models"] and record["readings"]


def test_a_candidate_the_backend_would_refuse_is_never_sent():
    record = review.candidate_record(_candidates("BBD")[0])
    assert review.record_problem({**record, "published": True}) and review.record_problem({**record, "value": 1574})
    assert review.record_problem({**record, "evidence": {**record["evidence"], "completeness": "reproducible"}})
    assert review.record_problem({**record, "evidence": {**record["evidence"], "reader_config": "nope"}})
    assert review.record_problem(record) is None


def test_a_flag_off_bad_candidate_is_still_a_bug_not_a_silent_skip():
    candidate = _candidates("BBD")[0]
    object.__setattr__(candidate, "evidence", {**candidate.evidence, "completeness": "reproducible"})
    with pytest.raises(review.ReviewCandidateRefused):
        review.submit_candidates(Plane(), "BBD", [candidate], env={})


def test_the_backend_refusal_surfaces_as_a_control_error():
    with pytest.raises(ControlError):
        review.submit_candidates(Plane(fail=403), "BBD", _candidates("BBD"), env=ON)


def test_delivery_in_a_run_locks_each_company_sends_releases_and_finishes():
    plane = Plane(locked={"ASX"})
    answers = review_demo.deliver_in_run(_pairs(), plane, env=ON, log=lambda *_: None)
    ops = [(c[0], c[1].get("symbol")) for c in plane.calls]
    assert ops[0] == ("start", None) and plane.calls[0][1]["triggerType"] == "manual" and plane.calls[0][1]["symbols"] == ["ABEV", "ASX", "BBD", "F", "RIO", "TSM"]
    assert ("review_candidates", "ASX") not in ops and answers["ASX"]["status"] == "locked"       # another run holds it: left alone
    assert [o for o in ops if o[0] == "release"] == [("release", s) for s in ("ABEV", "BBD", "F", "RIO", "TSM")]
    assert ops[-1] == ("finish", None) and plane.run_id == "run-1"
    assert sum(a["stored"] for a in answers.values()) == 9                                         # 11 cases, ASE's two held back


def test_delivery_in_a_run_does_nothing_while_the_flag_is_off():
    plane = Plane()
    review_demo.deliver_in_run(_pairs(), plane, env={}, log=lambda *_: None)
    assert plane.calls == []


def test_a_failed_delivery_fails_its_run_and_releases_its_lock():
    plane = Plane(fail=500)
    with pytest.raises(ControlError):
        review_demo.deliver_in_run(_pairs(), plane, env=ON, log=lambda *_: None)
    assert [c[0] for c in plane.calls][-2:] == ["release", "fail"]


def test_the_module_builds_no_publication_and_stores_nothing():
    tree = ast.parse(Path(review.__file__).read_text())
    imported = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)] + [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    assert not any(part in ("publication", "store", "steps") for name in imported for part in name.split("."))
