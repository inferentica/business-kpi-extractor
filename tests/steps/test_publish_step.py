"""The flag-gated way to L5 (kpi_extractor/steps/publish.py): nothing is built or sent unless L5_PUBLISH_ENABLED is
"true" or "1"; with it on, stored readings carrying v2 evidence become one contract-v2 request per filing, sent through
a (fake) control plane. Production never sets the flag."""
import pytest

from kpi_extractor.ops.control import ControlError
from kpi_extractor.steps import publish as step
from tests.ops.test_publication_v2 import COMPANY, fixture, registration, typed

ON = {"L5_PUBLISH_ENABLED": "true"}


class Control:
    run_id = "run-fixture-1"

    def __init__(self, fail: bool = False):
        self.calls, self.fail = [], fail

    def call(self, operation, **payload):
        self.calls.append((operation, payload))
        if self.fail:
            raise ControlError("publish failed (403): publication not enabled")
        return {"result": {"outcome": "committed"}}


def row(**change) -> dict:
    base = {"symbol": "FIX", "group_key": "segments", "kpi_key": "europe", "fiscal_year": "2026", "fiscal_period": "Q2",
            "period_end": "2026-06-27", "group_label": "Segments", "kpi_label": "Europe", "unit": "currency",
            "currency": "USD", "value": 10240000000.0, "method": "ai", "validation_status": "verified",
            "source_accession": "0000000000-26-000002"}
    return {**base, **change}


def reading(**change) -> step.EvidencedReading:
    return step.EvidencedReading(row=row(**change), evidence=(typed(fixture("valid_table")),), company_id=COMPANY,
                                 definition_ref="def:co_fixture:segments:europe:1", basis_ref="basis:co_fixture:segments:1",
                                 documents=(registration(),))


@pytest.mark.parametrize("value, on", [("true", True), ("1", True), ("TRUE", False), ("yes", False), ("", False), (None, False)])
def test_only_true_or_1_switches_it_on(value, on):
    assert step.publish_enabled({} if value is None else {"L5_PUBLISH_ENABLED": value}) is on


def test_with_the_flag_off_nothing_is_built_or_sent(monkeypatch):
    control = Control()
    monkeypatch.setattr(step, "requests_for", lambda *a, **k: pytest.fail("a request was built with the flag off"))
    assert step.publish_readings(control, [reading()], run_id="r", job="extract:FIX", env={}) == []
    assert control.calls == []


def test_with_the_flag_on_each_filing_is_one_request_sent_to_publish():
    control = Control()
    readings = [reading(), reading(kpi_key="asia", kpi_label="Asia")]
    outcomes = step.publish_readings(control, readings, run_id="run-fixture-1", job="extract:FIX", env=ON, log=lambda *_: None)
    assert [o["status"] for o in outcomes] == ["sent"]
    (operation, payload), = control.calls
    assert operation == "publish" and payload["contract_version"] == 2
    request = payload["request"]
    assert [o["kpi_key"] for o in request["observations"]] == ["europe", "asia"]
    assert [e["observation"] for e in request["events"]] == ["o1", "o2"]
    assert request["source_documents"] == [registration()]  # registered once though both readings cite it
    assert request["actor"]["kind"] == "extractor"


def test_only_figures_v1_stored_as_verified_with_the_same_value_are_published():
    control = Control()
    stored = {("segments", "europe", "2026", "Q2"): row(validation_status="needs_review"),
              ("segments", "asia", "2026", "Q2"): row(kpi_key="asia", value=1.0)}
    readings = [reading(), reading(kpi_key="asia"), reading(kpi_key="latam", validation_status="needs_review")]
    assert step.publish_readings(control, readings, run_id="r", job="j", stored=stored, env=ON) == []
    assert control.calls == []


def test_a_refused_request_is_reported_and_not_sent():
    control, logged = Control(), []
    partial = step.EvidencedReading(row=row(), evidence=(typed({**fixture("valid_table"), "completeness": "partial"}),),
                                    company_id=COMPANY, definition_ref="d", basis_ref="b", documents=(registration(),))
    outcomes = step.publish_readings(control, [partial], run_id="r", job="j", env=ON, log=logged.append)
    assert outcomes[0]["status"] == "refused" and "E-1" in outcomes[0]["reason"] and control.calls == []
    assert logged and "not sent" in logged[0]


def test_a_control_plane_refusal_never_fails_the_run():
    control = Control(fail=True)
    outcomes = step.publish_readings(control, [reading()], run_id="r", job="j", env=ON, log=lambda *_: None)
    assert outcomes[0]["status"] == "failed" and "403" in outcomes[0]["reason"] and len(control.calls) == 1


def test_the_pipeline_step_is_off_by_default(monkeypatch):
    monkeypatch.delenv("L5_PUBLISH_ENABLED", raising=False)

    class Pipeline(step.L5Publish):
        control, symbol, values, log = Control(), "FIX", {}, print
        evidenced = [reading()]

    pipeline = Pipeline()
    assert pipeline._publish_l5() == [] and pipeline.control.calls == []
    monkeypatch.setenv("L5_PUBLISH_ENABLED", "1")
    assert pipeline._publish_l5() == [] and pipeline.control.calls == []  # v1 stored no figure, so none is published
    pipeline.values = {("segments", "europe", "2026", "Q2"): row()}
    assert [o["status"] for o in pipeline._publish_l5()] == ["sent"]
