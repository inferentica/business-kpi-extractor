"""Printed-value consistency (contract v2 section 5) on the shared cases: tests/fixtures/evidence_v2_printed/cases.json is a
copy of quotiva-co/quotiva supabase/tests/contracts/evidence-v2-printed/cases.json; the database and TypeScript run the
same file."""
import json
from decimal import Decimal
from pathlib import Path

import pytest

from kpi_extractor.evidence.printed import printed_number, printed_value_problem, reporting_currency

CASES = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "evidence_v2_printed" / "cases.json").read_text())


@pytest.mark.parametrize("case", CASES["parse"], ids=lambda c: repr(c["text"]))
def test_parse(case):
    got = printed_number(case["text"])
    if case["number"] is None:
        assert got is None
    else:
        assert got is not None and got.number == Decimal(case["number"]) and got.decimals == case["decimals"]
        assert got.percent == case["percent"]


@pytest.mark.parametrize("case", CASES["check"], ids=lambda c: c.get("description", "")[:60])
def test_check(case):
    problem = printed_value_problem(case["evidence"], case["value"], case["unit"], case.get("currency"),
                                    reporting_currency(case.get("filing_currency"), case.get("issuer_currencies", [])))
    if case["problem"] is None:
        assert problem is None, problem
    else:
        assert problem is not None and case["problem"] in problem, problem
    if case["problem"] is not None and case["problem"].endswith(" "):
        return
    if case["problem"] is not None:          # a full refusal is the backend's own words
        assert problem.endswith(case["problem"]) or case["problem"] in problem
