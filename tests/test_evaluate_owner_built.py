"""The evaluation names an owner-built company run from an empty state (Phase 3 finalization: GOOGL's five golden misses
trace to the owner refresh reading nothing without owner-decided lines), so its misses are never silent."""
from kpi_extractor.evals.evaluate import EvalControl


class _Plane:
    run_id = "r"

    def call(self, operation, **payload):
        return {"spec": {"model": "owner", "groups": []}, "cik": "1652044"}


def test_stored_owner_built_list_is_recorded():
    control = EvalControl(_Plane(), stored_lists=True)
    state = control.call("symbol_state", symbol="GOOGL")
    assert state["values"] == [] and state["spec"]["model"] == "owner"
    assert control.owner_built_empty == {"GOOGL"}


def test_fresh_lists_record_nothing():
    control = EvalControl(_Plane(), stored_lists=False)
    control.call("symbol_state", symbol="GOOGL")
    assert control.owner_built_empty == set()
