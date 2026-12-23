"""Tests for all 4 P4-10 evaluate.py warm-mode fixes and GOOGL warm-vs-reader separation (Audit Item 22)."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from kpi_extractor.evals import evaluate
from kpi_extractor.evals.evaluate import EvalControl, evaluate_symbol, separate_mode_summaries
from kpi_extractor.pipeline import SymbolResult


class _FakeProvider:
    def __init__(self, state_by_symbol: dict[str, dict], cutoff: date | None = None):
        self.state_by_symbol = state_by_symbol
        self.cutoff = cutoff
        self.calls: list[str] = []

    def state(self, symbol: str) -> dict:
        self.calls.append(symbol)
        return self.state_by_symbol[symbol]


class _FakePlane:
    def __init__(self):
        self.run_id = "run_test"
        self.calls: list[tuple[str, dict]] = []

    def call(self, operation: str, **payload) -> dict:
        self.calls.append((operation, payload))
        if operation == "start":
            return {"runId": "run_test"}
        if operation == "symbol_state":
            raise AssertionError("main() must use state_provider instead of bypassing with raw symbol_state")
        return {}


def test_warm_mode_preserves_filings_values_and_v2_metadata():
    filings = [{"accession": "0001652044-25-000010", "filed_at": "2025-04-25", "status": "done"}]
    values = [{"group_key": "segments", "kpi_key": "cloud", "value": 100}]
    provider = _FakeProvider({
        "GOOGL": {
            "spec": {"model": "owner", "version": 4, "groups": []},
            "curations": [{"group_key": "segments", "members_key": "m", "chosen": ["a"]}],
            "filings": filings,
            "values": values,
            "cik": "1652044",
            "exact": False,
            "limitations": ["v1_specifications: not exact"],
            "registry": {"entities": []},
            "classification_status": "unknown",
        }
    })
    control = EvalControl(_FakePlane(), mode="warm", state_provider=provider)
    got = control.call("symbol_state", symbol="GOOGL")
    assert got["filings"] == filings
    assert got["values"] == values
    assert got["curations"] == [{"group_key": "segments", "members_key": "m", "chosen": ["a"]}]
    assert got["spec"]["model"] == "owner"
    assert got["cik"] == "1652044"
    assert got["exact"] is False
    assert got["limitations"] == ["v1_specifications: not exact"]
    assert got["registry"] == {"entities": []}
    assert got["classification_status"] == "unknown"
    assert control.owner_built_empty == set()
    assert control.state_meta["GOOGL"]["exact"] is False


def test_evaluate_symbol_warm_passes_cutoff_and_force_false(monkeypatch):
    captured: dict = {}

    class _FakePipeline:
        def __init__(self, control, symbol, quarters, force, today=None, log=None):
            self.control = control
            captured["mode"] = control.mode
            captured["symbol"] = symbol
            captured["force"] = force
            captured["today"] = today

        def run(self):
            self.control.call("symbol_state", symbol=captured["symbol"])
            return SymbolResult(captured["symbol"])

    provider = _FakeProvider(
        {"GOOGL": {"spec": {"model": "owner"}, "filings": [{"accession": "A1"}], "values": [], "cik": "1652044",
                   "exact": False, "limitations": ["lim_a"]}},
        cutoff=date(2025, 6, 30),
    )
    monkeypatch.setenv("KPI_EVAL_MODE", "warm")
    monkeypatch.setenv("KPI_EVAL_LISTS", "fresh")  # KPI_EVAL_MODE takes precedence!
    monkeypatch.setattr(evaluate, "SymbolPipeline", _FakePipeline)
    monkeypatch.setattr("kpi_extractor.evals.state_provider.provider_from_env", lambda _p: provider)

    result, _vals, _spec = evaluate_symbol(_FakePlane(), "GOOGL", 4)
    assert captured == {"mode": "warm", "symbol": "GOOGL", "force": False, "today": date(2025, 6, 30)}
    assert getattr(result, "state_exact") is False
    assert getattr(result, "state_limitations") == ["lim_a"]


def test_evaluate_symbol_uses_env_cutoff_when_provider_has_no_cutoff(monkeypatch):
    captured: dict = {}

    class _FakePipeline:
        def __init__(self, control, symbol, quarters, force, today=None, log=None):
            captured["today"] = today
            captured["force"] = force

        def run(self):
            return SymbolResult("AAPL")

    provider = _FakeProvider({"AAPL": {"spec": None, "cik": "320193"}})
    monkeypatch.setenv("KPI_EVAL_MODE", "reader")
    monkeypatch.setenv("KPI_EVAL_CUTOFF", "2025-05-15")
    monkeypatch.setattr(evaluate, "SymbolPipeline", _FakePipeline)
    monkeypatch.setattr("kpi_extractor.evals.state_provider.provider_from_env", lambda _p: provider)

    evaluate_symbol(_FakePlane(), "AAPL", 4)
    assert captured == {"today": date(2025, 5, 15), "force": False}


class _InlinePool:
    def __init__(self, _workers):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def map(self, fn, *iterables):
        return [fn(*args) for args in zip(*iterables)]


def test_main_skips_score_lists_in_warm_and_uses_state_provider(monkeypatch, tmp_path: Path):
    golden_path = tmp_path / "golden.json"
    golden_path.write_text(json.dumps([
        {"symbol": "GOOGL", "period_end": "2025-03-31", "label": "Cloud", "unit": "currency", "value": 10},
    ]))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BUSINESS_KPI_WORKFLOW_URL", "https://example.invalid")
    monkeypatch.setenv("KPI_EVAL_MODE", "warm")
    monkeypatch.setenv("KPI_EVAL_LISTS", "fresh")

    fake_plane = _FakePlane()
    monkeypatch.setattr(evaluate, "ControlPlane", lambda _url: fake_plane)
    monkeypatch.setattr(evaluate, "configure_identity", lambda: None)
    monkeypatch.setattr(evaluate, "company_pool", _InlinePool)

    score_lists_called = []
    monkeypatch.setattr(evaluate, "score_lists", lambda *a, **kw: score_lists_called.append(True))

    provider = _FakeProvider({"GOOGL": {"spec": {"model": "owner", "owner_edited_at": "2025-01-01"}}})
    monkeypatch.setattr("kpi_extractor.evals.state_provider.provider_from_env", lambda _p: provider)

    def _fake_eval(_plane, symbol, _quarters):
        res = SymbolResult(symbol)
        res.state_exact = False
        res.state_limitations = ["v1_specifications: not exact"]
        return res, [], {"groups": []}

    monkeypatch.setattr(evaluate, "evaluate_symbol", _fake_eval)

    evaluate.main(["--golden", str(golden_path), "--workers", "1"])
    assert score_lists_called == []
    start_call = next(payload for op, payload in fake_plane.calls if op == "start")
    assert start_call["forceRefresh"] is False
    report = json.loads((tmp_path / "eval-results" / "report.json").read_text())
    assert report["mode"] == "warm"
    assert report["stateExact"] is False
    assert report["stateLimitations"] == {"GOOGL": ["v1_specifications: not exact"]}


def test_main_uses_state_provider_for_score_lists_in_cold_mode(monkeypatch, tmp_path: Path):
    golden_path = tmp_path / "golden.json"
    golden_path.write_text(json.dumps([
        {"symbol": "AAPL", "period_end": "2025-03-31", "label": "iPhone", "unit": "currency", "value": 10},
    ]))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BUSINESS_KPI_WORKFLOW_URL", "https://example.invalid")
    monkeypatch.setenv("KPI_EVAL_MODE", "cold")

    fake_plane = _FakePlane()
    monkeypatch.setattr(evaluate, "ControlPlane", lambda _url: fake_plane)
    monkeypatch.setattr(evaluate, "configure_identity", lambda: None)
    monkeypatch.setattr(evaluate, "company_pool", _InlinePool)

    score_lists_called = []
    monkeypatch.setattr(evaluate, "score_lists", lambda *a, **kw: (score_lists_called.append(True), {
        "companies": 1, "precision": 1.0, "recall": 1.0, "current": 1, "history": 0,
    })[1])

    provider = _FakeProvider({"AAPL": {"spec": {"owner_edited_at": "2025-01-01", "groups": []}, "values": []}})
    monkeypatch.setattr("kpi_extractor.evals.state_provider.provider_from_env", lambda _p: provider)
    monkeypatch.setattr(evaluate, "evaluate_symbol", lambda _p, sym, _q: (SymbolResult(sym), [], {"groups": []}))

    evaluate.main(["--golden", str(golden_path), "--workers", "1"])
    assert score_lists_called == [True]
    assert provider.calls == ["AAPL"]
    start_call = next(payload for op, payload in fake_plane.calls if op == "start")
    assert start_call["forceRefresh"] is True


def test_reader_mode_separates_googl_owner_built_empty_from_non_owner_denominator():
    golden = [
        {"symbol": "GOOGL", "period_end": "2025-03-31", "label": "Cloud", "unit": "currency", "value": 100},
        {"symbol": "AAPL", "period_end": "2025-03-31", "label": "iPhone", "unit": "currency", "value": 500},
    ]
    captured = {
        "GOOGL": [],
        "AAPL": [{
            "group_key": "prod", "kpi_key": "iphone", "group_label": "Products", "kpi_label": "iPhone",
            "fiscal_year": "2025", "fiscal_period": "Q2", "period_end": "2025-03-31",
            "unit": "currency", "value": 500, "validation_status": "verified",
        }],
    }
    report = evaluate.score(golden, captured)
    separate_mode_summaries(report, golden, captured, owner_empty={"GOOGL"}, mode="reader")
    assert report["mode"] == "reader"
    assert report["ownerBuiltEmptyState"] == ["GOOGL"]
    assert report["readerNonOwnerSummary"]["correct"] == 1
    assert report["readerNonOwnerSummary"]["total"] == 1
    assert report["readerNonOwnerSummary"]["recall"] == 1.0
    assert report["ownerBuiltEmptySummary"] == {"companies": ["GOOGL"], "total": 1, "missing": 1}


def test_invalid_eval_mode_raises(monkeypatch):
    import pytest

    monkeypatch.setenv("KPI_EVAL_MODE", "bogus")
    with pytest.raises(ValueError, match="invalid KPI_EVAL_MODE"):
        evaluate._eval_mode()


def test_errored_symbol_before_state_load_sets_state_exact_false(monkeypatch, tmp_path: Path):
    class _CrashPipeline:
        def __init__(self, *_a, **_kw):
            pass

        def run(self):
            raise RuntimeError("boom before symbol_state")

    monkeypatch.setenv("KPI_EVAL_MODE", "warm")
    monkeypatch.setattr(evaluate, "SymbolPipeline", _CrashPipeline)
    monkeypatch.setattr("kpi_extractor.evals.state_provider.provider_from_env", lambda _p: _FakeProvider({}))
    res, _vals, _spec = evaluate_symbol(_FakePlane(), "FAILCO", 4)
    assert getattr(res, "state_exact") is False
    assert any("state_not_loaded" in x for x in getattr(res, "state_limitations"))


def test_main_prints_reader_non_owner_summary_to_stdout_and_step_summary(monkeypatch, tmp_path: Path, capsys):
    golden_path = tmp_path / "golden.json"
    golden_path.write_text(json.dumps([
        {"symbol": "GOOGL", "period_end": "2025-03-31", "label": "Cloud", "unit": "currency", "value": 100},
        {"symbol": "AAPL", "period_end": "2025-03-31", "label": "iPhone", "unit": "currency", "value": 500},
    ]))
    step_summary = tmp_path / "summary.md"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BUSINESS_KPI_WORKFLOW_URL", "https://example.invalid")
    monkeypatch.setenv("KPI_EVAL_MODE", "reader")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(step_summary))

    fake_plane = _FakePlane()
    monkeypatch.setattr(evaluate, "ControlPlane", lambda _url: fake_plane)
    monkeypatch.setattr(evaluate, "configure_identity", lambda: None)
    monkeypatch.setattr(evaluate, "company_pool", _InlinePool)
    monkeypatch.setattr("kpi_extractor.evals.state_provider.provider_from_env", lambda _p: _FakeProvider({}))

    def _fake_eval(_plane, symbol, _q):
        if symbol == "GOOGL":
            return SymbolResult(symbol, errors=["owner_built_empty_state: empty"]), [], None
        return SymbolResult(symbol), [{
            "group_key": "prod", "kpi_key": "iphone", "group_label": "Products", "kpi_label": "iPhone",
            "fiscal_year": "2025", "fiscal_period": "Q2", "period_end": "2025-03-31",
            "unit": "currency", "value": 500, "validation_status": "verified",
        }], None

    monkeypatch.setattr(evaluate, "evaluate_symbol", _fake_eval)
    evaluate.main(["--golden", str(golden_path), "--workers", "1"])
    out = capsys.readouterr().out
    assert "Reader non-owner summary" in out
    assert "GOOGL" in out
    assert "1/1 correct" in out
    assert "Reader non-owner summary" in step_summary.read_text()
