import io
import json
import urllib.error

import pytest

from kpi_extractor.ops import control as control_module
from kpi_extractor.ops.control import ControlError, ControlPlane


def _plane(monkeypatch, replies):
    plane = ControlPlane("https://example.test/functions/v1/business-kpi-workflow")
    monkeypatch.setattr(plane, "_oidc_token", lambda: "token")
    monkeypatch.setattr(control_module.time, "sleep", lambda _seconds: None)
    calls = []

    def urlopen(request, timeout=None):
        calls.append(request)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(json.dumps(reply).encode())
    monkeypatch.setattr(control_module.urllib.request, "urlopen", urlopen)
    return plane, calls


def _http(code, detail):
    return urllib.error.HTTPError("https://example.test", code, "x", {}, io.BytesIO(detail.encode()))


def test_a_token_check_that_timed_out_is_asked_again(monkeypatch):
    plane, calls = _plane(monkeypatch, [_http(401, '{"error":"Invalid GitHub OIDC token: request timed out"}'), {"ok": True}])
    assert plane.call("store", symbol="PHG") == {"ok": True} and len(calls) == 2


def test_a_refused_token_still_fails_at_once(monkeypatch):
    plane, calls = _plane(monkeypatch, [_http(401, '{"error":"Repository is not allowed"}'), {"ok": True}])
    with pytest.raises(ControlError):
        plane.call("store", symbol="PHG")
    assert len(calls) == 1


def test_githubs_token_service_is_asked_again_after_an_outage(monkeypatch):
    plane = ControlPlane("https://example.test/functions/v1/business-kpi-workflow")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://token.example.test/?x=1")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "t")
    monkeypatch.setattr(control_module.time, "sleep", lambda _seconds: None)
    replies = [_http(503, "unavailable"), io.BytesIO(json.dumps({"value": "oidc"}).encode())]

    def urlopen(request, timeout=None):
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply
    monkeypatch.setattr(control_module.urllib.request, "urlopen", urlopen)
    assert plane._oidc_token() == "oidc"


def test_a_company_is_run_again_once_after_a_temporary_sec_failure(monkeypatch):
    import httpx
    from kpi_extractor.ops import cli
    monkeypatch.setattr(cli, "COMPANY_RETRY_WAIT", 0)
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ReadTimeout("The read operation timed out")
        return cli.SymbolResult("PRU", values=3)

    assert cli.run_symbol("PRU", flaky, log=lambda *_: None).values == 3 and len(calls) == 2
    # Transient shared SEC retry exhaustion (e.g. grant_concurrency_limit burst) is retried once at company level.
    from kpi_extractor.sources.shared_sec import SharedSecAccessError, SharedSecRetryExhaustedError
    sec_calls = []

    def contended():
        sec_calls.append(1)
        if len(sec_calls) == 1:
            raise SharedSecRetryExhaustedError("Exhausted retries waiting for grant_concurrency_limit")
        return cli.SymbolResult("ERIC", values=5)

    assert cli.run_symbol("ERIC", contended, log=lambda *_: None).values == 5 and len(sec_calls) == 2
    # Fail-closed shared SEC auth/budget refusals are never retried.
    denied_calls = []

    def denied():
        denied_calls.append(1)
        raise SharedSecAccessError("Shared SEC acquisition refused (HTTP 403: grant_scope_denied)")

    assert "SharedSecAccessError" in cli.run_symbol("Y", denied, log=lambda *_: None).errors[0] and len(denied_calls) == 1
    # A failure trying again cannot cure is the company's result at once.
    broken = lambda: (_ for _ in ()).throw(ValueError("bad list"))  # noqa: E731
    assert cli.run_symbol("X", broken, log=lambda *_: None).errors == ["ValueError: bad list"]


def test_offpeak_waits_only_in_deepseek_peak_hours():
    from datetime import datetime, timezone
    from kpi_extractor.ops.offpeak import is_peak, seconds_until_offpeak
    friday_peak = datetime(2026, 11, 6, 8, 30, tzinfo=timezone.utc)
    assert is_peak(friday_peak) and seconds_until_offpeak(friday_peak) == 90 * 60 + 1
    assert seconds_until_offpeak(datetime(2026, 11, 6, 3, 59, tzinfo=timezone.utc)) == 61
    assert not is_peak(datetime(2026, 11, 6, 13, 0, tzinfo=timezone.utc))
    assert not is_peak(datetime(2026, 11, 7, 8, 0, tzinfo=timezone.utc))  # Saturday
    assert seconds_until_offpeak(datetime(2026, 11, 8, 2, 0, tzinfo=timezone.utc)) == 0


def test_the_checker_flags_a_per_unit_scale_a_year_row_and_an_unnamed_place():
    from kpi_extractor.quality.audit_check import Fetcher, check_figure
    html = """<table><tr><td>($ in millions)</td><td>Q3 2026</td></tr>
<tr><td>Revenue per package</td><td>15.32</td></tr><tr><td>2025</td><td>1,210</td></tr>
<tr><td>International Businesses</td><td>53,903</td></tr></table>"""
    fetcher = Fetcher(); fetcher.raw["https://example.com/x.htm"] = html
    def check(kpi, row, value, unit="currency"):
        item = {"symbol": "X", "kpi": f"Operating Metrics / {kpi}", "period": "Q3 2026", "periodEnd": "2026-09-30", "value": value,
                "unit": unit, "currency": "USD", "source": "https://example.com/x.htm"}
        return check_figure(item, {"locator": {"table": "A_T0", "row": row, "col": 1, "scale": 1e6}}, fetcher).flags
    assert any("per-unit" in f for f in check("Revenue per Package", 1, 15_320_000))
    assert any("row is a year" in f for f in check("Pre-Owned Home Sales", 2, 1210, "count"))
    assert any("names a place" in f for f in check("Japan Account Balances", 3, 53_903_000_000))
    assert check("Total Revenue", 3, 53_903_000_000) == ["row label shares no word with the KPI: 'International Businesses'"]


def test_the_checker_flags_a_count_scaled_with_no_scale_stated_for_it():
    from kpi_extractor.quality.audit_check import Fetcher, check_figure
    html = """<table><tr><td></td><td>2025</td></tr><tr><td>Revenue:</td><td>(in thousands)</td></tr>
<tr><td>Separated NdPr products</td><td></td></tr><tr><td>NdPr Production Volume (MTs)</td><td>721</td></tr>
<tr><td>Avg. daily package volume (000s):</td><td></td></tr><tr><td>Total U.S. domestic ADV</td><td>14,716</td></tr></table>"""
    fetcher = Fetcher(); fetcher.raw["https://example.com/x.htm"] = html
    def flags(kpi, row, value):
        item = {"symbol": "X", "kpi": f"Operating Metrics / {kpi}", "period": "Q3 2025", "periodEnd": "2025-09-30", "value": value,
                "unit": "count", "source": "https://example.com/x.htm"}
        return check_figure(item, {"locator": {"table": "A_T0", "row": row, "col": 1, "scale": 1000}}, fetcher).flags
    assert any("no scale stated" in f for f in flags("NdPr Production Volume", 3, 721_000))
    assert not any("no scale stated" in f for f in flags("U.S. Domestic Average Daily Package Volume", 5, 14_716_000))


def test_a_trial_given_a_list_serves_it_as_the_stored_row():
    from kpi_extractor.evals.evaluate import EvalControl
    spec = {"version": 2, "groups": [{"key": "operating", "label": "Operating Metrics", "kind": "metric", "kpis": []}],
            "names": {}, "sourceAccession": "0001"}
    class Plane:
        def call(self, operation, **payload):
            return {"cik": 1524358, "spec": {"version": 9}}
    control = EvalControl(plane=Plane(), fixed_lists={"MP": spec})
    state = control.call("symbol_state", symbol="MP")
    assert state["spec"] == {"groups": spec["groups"], "names": {}, "version": 2, "source_accession": "0001"}
    assert state["cik"] == 1524358  # the registry's, so the company opens from its archived filing list


def test_the_rule_replay_reads_a_stored_figure_again_and_names_the_change():
    from kpi_extractor.quality.audit_check import Fetcher
    from kpi_extractor.evals.rule_replay import replay_value
    html = """<table><tr><td></td><td>2025</td></tr><tr><td>Revenue:</td><td>(in thousands)</td></tr>
<tr><td>Separated NdPr products</td><td></td></tr><tr><td>NdPr Production Volume (MTs)</td><td>721</td></tr></table>"""
    fetcher = Fetcher(); fetcher.raw["https://example.com/x.htm"] = html
    stored = {"symbol": "MP", "group_key": "kpi_operating", "kpi_key": "ndpr", "group_label": "Operating Metrics",
              "group_kind": "metric", "kpi_label": "NdPr Production Volume (MTs)", "unit": "count", "value": 721_000.0,
              "validation_status": "verified", "method": "ai", "period_end": "2025-09-30", "fiscal_period": "Q3",
              "fiscal_year": "2025", "currency": None, "source_url": "https://example.com/x.htm",
              "locator": {"table": "A_T0", "row": 3, "col": 1, "row_label": "NdPr Production Volume (MTs)", "scale": 1.0}}
    result = replay_value(stored, fetcher)
    assert result.change == "value" and result.after == 721
    assert replay_value({**stored, "value": 721.0}, fetcher).change == "same"
    assert replay_value({**stored, "locator": {"tagged": True}}, fetcher) is None


def test_the_quick_set_scores_one_company_for_each_way_of_reading():
    import json
    from pathlib import Path
    from kpi_extractor.evals.evaluate import QUICK_SET, quick_set
    golden = json.loads((Path(__file__).parents[2] / "evals" / "golden.json").read_text())
    quick = quick_set(golden)
    # Every quick-set company has golden values, and the set stays well under the full set.
    assert {item["symbol"] for item in quick} == set(QUICK_SET)
    assert len(quick) == 54 and len(golden) == 95


def test_an_evaluation_asks_again_only_when_told(monkeypatch):
    from kpi_extractor.ops.control import ControlPlane
    sent = []

    class Plane(ControlPlane):
        def call(self, operation, **payload):
            sent.append(payload)
            return {"content": "{}", "callId": "c1"}
    plane = Plane("https://example.test/functions/v1/business-kpi-workflow")
    plane.ai("AAPL", "locate", "system", "user", False)
    monkeypatch.setenv("KPI_FRESH_ANSWERS", "1")
    plane.ai("AAPL", "locate", "system", "user", False)
    assert "fresh" not in sent[0] and sent[1]["fresh"] is True


def test_a_trials_reused_list_is_not_audited():
    from kpi_extractor.evals.evaluate import EvalControl
    asked = []

    class Plane:
        def ai(self, *args, **kwargs):
            asked.append(args[1])
            return "answer"
    control = EvalControl(Plane(), fixed_lists={"USB": {"groups": [{"key": "g"}]}})
    assert str(control.ai("USB", "maintain", "system", "user", True)) == "{}" and asked == []
    assert control.ai("USB", "locate", "system", "user", False) == "answer" and asked == ["locate"]
    assert control.ai("PNC", "maintain", "system", "user", True) == "answer"  # a list written fresh is audited
