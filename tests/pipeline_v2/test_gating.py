"""The registry flow is a gated local development path (Quotiva V2 Phase 3 finalization §7.4): off by default, off in
production, and its local control plane is a test boundary that cannot reach anything but this machine."""
import subprocess
import sys
from pathlib import Path

import pytest

from kpi_extractor.mappings.owner_path import RegistryPathDisabled
from kpi_extractor.ops.control import ControlError, ControlPlane, LocalControlPlane
from kpi_extractor.steps.registry_flow import RegistryFlow, registry_flow_enabled
from kpi_extractor.steps.registry_stage import RegistryStage, stage_enabled

ROOT = Path(__file__).resolve().parents[2]
ON = {"QUOTIVA_REGISTRY_DEV_PATH": "1", "L5_PUBLISH_ENABLED": "true"}


@pytest.mark.parametrize("env", [{}, {"QUOTIVA_REGISTRY_DEV_PATH": "1"}, {"L5_PUBLISH_ENABLED": "true"},
                                 {"QUOTIVA_REGISTRY_DEV_PATH": "true", "L5_PUBLISH_ENABLED": "true"},
                                 {"QUOTIVA_REGISTRY_DEV_PATH": "1", "L5_PUBLISH_ENABLED": "yes"}])
def test_off_unless_both_flags_are_on(env):
    assert not registry_flow_enabled(env) and not stage_enabled(env)
    with pytest.raises(RegistryPathDisabled):
        RegistryFlow(object(), "co_x", env=env)


def test_on_only_with_both_flags():
    assert registry_flow_enabled(ON) and stage_enabled(ON)
    assert RegistryFlow(object(), "co_x", env=ON).company_id == "co_x"


class Recording:
    run_id = "r"

    def __init__(self):
        self.calls = []

    def call(self, operation, **payload):
        self.calls.append(operation)
        return {}


def test_the_pipeline_stage_does_nothing_when_off(monkeypatch):
    for name in ON:
        monkeypatch.delenv(name, raising=False)
    stage = RegistryStage()
    stage.control = Recording()
    assert stage._registry_stage([object()]) == []
    assert stage.control.calls == []


def test_a_production_run_imports_none_of_the_flow():
    code = ("import sys, kpi_extractor.pipeline; "
            "print(sorted(m for m in sys.modules if m.endswith(('registry_flow', 'registry_backfill', 'registry_eligibility', "
            "'filing_bytes')) or '.mappings' in m))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT,
                         env={"PYTHONPATH": str(ROOT), "PATH": "/usr/bin:/bin"}, check=True)
    assert out.stdout.strip() == "[]"


@pytest.mark.parametrize("url", ["https://uyctfctddoknjchvtmyy.supabase.co/functions/v1/business-kpi-workflow",
                                 "http://10.0.0.5:8000/", "https://127.0.0.1:9/", "http://example.com/"])
def test_the_local_control_plane_refuses_anything_but_this_machine(url):
    with pytest.raises(ControlError, match="this machine only"):
        LocalControlPlane(url, "r", env={"QUOTIVA_LOCAL_TEST": "on"})


def test_the_local_control_plane_needs_the_local_test_flag():
    with pytest.raises(ControlError, match="QUOTIVA_LOCAL_TEST"):
        LocalControlPlane("http://127.0.0.1:9/", "r", env={})


def test_the_local_control_plane_asks_no_model_and_calls_only_the_flow_operations():
    control = LocalControlPlane("http://127.0.0.1:9/", "r", env={"QUOTIVA_LOCAL_TEST": "on"})
    for call in (lambda: control.ai("X", "read", "s", "u", False), lambda: control.ocr("X", "p", "f", b""),
                 lambda: control.call("store"), lambda: control.call("start"), lambda: control.call("archive_put")):
        with pytest.raises(ControlError):
            call()
    assert control.calls == []


def test_the_production_control_plane_is_unchanged(monkeypatch):
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_URL", raising=False)
    with pytest.raises(ControlError, match="GitHub OIDC"):
        ControlPlane("http://127.0.0.1:9/")._oidc_token()


def test_the_stage_reads_each_reports_period_and_acceptance_from_the_run():
    """The automated path's report refs carry no period (the XBRL reading records it on the filing) and the SEC source's
    filing object knows EDGAR's acceptance second; the stage reads both rather than skipping the report (found by the
    complete SymbolPipeline invocation, pipeline_v2_symbol_test.ts)."""
    from datetime import date, datetime, timezone
    from types import SimpleNamespace

    from kpi_extractor.sources.base import FilingRef
    from kpi_extractor.steps.registry_stage import _recorded_period, _reported_period, accepted_at
    filing = SimpleNamespace(acceptance_datetime=datetime(2026, 2, 4, 21, 5, 7, tzinfo=timezone.utc), period_of_report="2025-12-31")
    ref = FilingRef("0001652044-26-000018", "10-K", date(2026, 2, 5), "periodic_report", "https://www.sec.gov/x.htm",
                    filing=filing)
    assert accepted_at(ref) == "2026-02-04T21:05:07Z"
    assert accepted_at(FilingRef("a", "10-Q", date(2026, 5, 6), "periodic_report", "u")) == "2026-05-06"
    assert _recorded_period({"period_end": "2025-12-31"}) == date(2025, 12, 31) and _recorded_period(None) is None
    assert _reported_period(ref) == date(2025, 12, 31)


def test_the_stage_finds_the_company_among_the_runs_companies_by_cik():
    from types import SimpleNamespace
    calls = []

    class Control:
        def call(self, operation, **_payload):
            calls.append(operation)
            return {"companies": [{"company_id": "co_a", "cik": "0000000001"}, {"company_id": "co_b", "cik": "1652044"}]}

    stage = RegistryStage()
    stage.control, stage.log, stage.symbol = Control(), lambda line: None, "X"
    stage.profile = SimpleNamespace(cik=1652044)
    assert stage._run_company(ControlError) == "co_b" and calls == ["l5_slots"]
    stage.profile = SimpleNamespace(cik=999)
    assert stage._run_company(ControlError) is None
