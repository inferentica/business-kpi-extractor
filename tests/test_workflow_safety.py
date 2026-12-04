"""Workflow execution boundaries, checked offline from the workflow files (never by running a workflow).

A merge or push must never start a production-connected run by itself: anything that calls the production control
plane (`BUSINESS_KPI_WORKFLOW_URL`: extraction runs, evaluation runs, AI usage records) or writes through
statements-store starts only by hand or on an established schedule. Background: the backend's engineering standards
(merge safety, workflow governance) and the 2026-12-04 incident in its production audit backlog, where a merge's push
started the Evaluate workflow's quick golden set."""
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
CONTROL_PLANE = "BUSINESS_KPI_WORKFLOW_URL"
UNATTENDED = {"push", "pull_request", "pull_request_target", "workflow_run"}


def _load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


def _triggers(workflow: dict) -> set[str]:
    on = workflow.get("on", workflow.get(True))  # YAML 1.1 reads a bare `on` key as True
    if isinstance(on, str):
        return {on}
    if isinstance(on, list):
        return set(on)
    return set(on or {})


def test_every_workflow_file_parses():
    names = sorted(p.name for p in WORKFLOWS.glob("*.yml"))
    assert names, "no workflows found"
    for name in names:
        assert isinstance(_load(name), dict), name


@pytest.mark.parametrize("path", sorted(WORKFLOWS.glob("*.yml")), ids=lambda p: p.name)
def test_no_push_or_pull_request_starts_a_control_plane_run(path):
    text = path.read_text()
    if CONTROL_PLANE not in text:
        return
    unattended = _triggers(yaml.safe_load(text)) & UNATTENDED
    assert not unattended, f"{path.name} calls the production control plane and is started by {sorted(unattended)}"


def test_evaluate_runs_only_by_hand_or_on_its_schedule():
    assert _triggers(_load("evaluate.yml")) == {"workflow_dispatch", "schedule"}


def test_extraction_runs_only_by_hand():
    assert _triggers(_load("extract.yml")) == {"workflow_dispatch"}


def test_statements_write_to_quotiva_only_by_hand_on_main():
    store = _load("statements.yml")["jobs"]["store"]["if"]
    assert "github.ref == 'refs/heads/main'" in store and "github.event_name == 'workflow_dispatch'" in store
    assert "inputs.store != 'no'" in store
