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


class _WarmPlane:
    run_id = "r"

    def call(self, operation, **payload):
        return {"spec": {"model": "owner", "groups": []}, "values": [{"kpi_key": "x"}], "curations": [], "cik": "1"}


def test_warm_mode_gives_the_owner_state_so_the_owner_refresh_runs():
    control = EvalControl(_WarmPlane(), mode="warm")
    state = control.call("symbol_state", symbol="MTCH")
    assert state["values"] == [{"kpi_key": "x"}] and state["spec"]["model"] == "owner"
    assert control.owner_built_empty == set()


def test_cold_mode_starts_from_nothing():
    control = EvalControl(_WarmPlane(), mode="cold")
    assert control.call("symbol_state", symbol="MTCH")["spec"] is None


def test_state_provider_is_independent_of_mode_and_local_refuses_remote():
    from datetime import date
    import pytest
    from kpi_extractor.evals.state_provider import LocalStateProvider

    class _Provider:
        def state(self, symbol):
            return {"spec": {"model": "owner"}, "values": [{"kpi_key": "local"}], "cik": "9"}

    control = EvalControl(_WarmPlane(), mode="warm", state_provider=_Provider())
    assert control.call("symbol_state", symbol="MTCH")["values"] == [{"kpi_key": "local"}]
    with pytest.raises(ValueError):
        LocalStateProvider(date(2026, 6, 30), host="db.example.com")
    with pytest.raises(ValueError):
        LocalStateProvider(date(2026, 6, 30), database="quotiva_prod")
