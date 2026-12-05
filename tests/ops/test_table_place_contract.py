"""The table-place rule shared with the backend (supabase/tests/contracts/table-place/cases.json, copied here): the
extractor's SlotBook check gives the same answer as registry.table_place_problem for every case (MTCH Q3 2026 lessons:
footnote markers, literal row, heading or section path; L-20261206-GENERAL-table-mapping-place)."""
import json
from pathlib import Path

import pytest

from kpi_extractor.ops.slots import _at_mapping

CASES = json.loads((Path(__file__).parents[1] / "fixtures" / "table_place_cases.json").read_text())["cases"]


class _Record:
    mapping_ref = None
    completeness = "reproducible"

    def __init__(self, locator):
        self._locator = locator

    def payload(self):
        return {"kind": "table", "completeness": "reproducible", "locator": self._locator}


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_extractor_agrees_with_the_backend(case):
    mapping = {"source_kind": "table", "locator": case["mapping"]}
    assert _at_mapping(_Record(case["record"]), mapping, {"fiscal_period": "Q3"}) is case["at_place"]
