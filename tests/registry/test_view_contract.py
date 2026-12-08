"""RegistryView derives what the backend derives (Phase 3 finalization §6.5): the shared state written by the backend's
registry_time_test.ts (company_view plus registry.certainty per series and period) is read here and every answer must
agree. Ordering is the recording order (feed_seq, seq), never the relationship ID."""
import json
from pathlib import Path

from kpi_extractor.registry.view import RegistryView

STATE = json.loads((Path(__file__).parents[1] / "fixtures" / "registry_time" / "view.json").read_text())


def test_certainty_per_period_matches_the_backend():
    view = RegistryView.of(STATE["view"])
    for key, expected in STATE["certainty"].items():
        kpi, period = key.split("|")
        p = None if period == "all" else {"fiscal_year": "2026", "fiscal_period": period}
        assert view.certainty("segments", kpi, p) == expected, key


def test_recording_order_not_the_identifier_decides():
    view = RegistryView.of(STATE["view"])
    shuffled = RegistryView.of({**STATE["view"], "relationships": sorted(STATE["view"]["relationships"], key=lambda r: r["relationship_id"])})
    for key in STATE["certainty"]:
        kpi, period = key.split("|")
        p = None if period == "all" else {"fiscal_year": "2026", "fiscal_period": period}
        assert shuffled.certainty("segments", kpi, p) == view.certainty("segments", kpi, p)


def test_structural_link_is_no_verified_identity():
    view = RegistryView.of({"company_id": "co_x", "links": [{"group_key": "g", "kpi_key": "k", "metric_id": "met_1", "status": "structural"}]})
    assert view.verification("g", "k") == "structural"
    assert view.certainty("g", "k") == "resolved"   # no open question, still not verified
    mapping = {"group_key": "g", "kpi_key": "k", "metric_id": "met_1", "definition_ref": "d", "basis_ref": "b", "state": "test_active",
               "period_semantics": "quarter"}
    assert "no established identity link" in view.mapping_applies(mapping, {"fiscal_year": "2026", "fiscal_period": "Q2"})
    assert "does not read FY" in view.mapping_applies(mapping, {"fiscal_year": "2026", "fiscal_period": "FY"})
