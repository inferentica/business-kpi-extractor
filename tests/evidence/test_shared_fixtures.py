"""The shared evidence fixtures (contracts X-5): tests/fixtures/evidence_v2/ is a copy of quotiva-co/quotiva
supabase/tests/contracts/evidence-v2/. This package's validator must agree with the backend's on every case."""
import json
from pathlib import Path

import pytest

from kpi_extractor.evidence import evidence_problem

FIXTURES = sorted((Path(__file__).resolve().parents[1] / "fixtures" / "evidence_v2").glob("*.json"))


def test_fixtures_present():
    assert len(FIXTURES) >= 30


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_validator_agrees_with_fixture(path):
    case = json.loads(path.read_text())
    problem = evidence_problem(case["evidence"])
    expected = case["expect"]["problem"]
    if expected is None:
        assert problem is None, problem
    else:
        assert problem is not None and expected in problem, problem
