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
