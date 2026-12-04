"""The flag-gated way to L5 (kpi_extractor/steps/publish.py, ops/slots.py) through a fake control plane that answers
`l5_slots` and `publish`. Nothing is read, built or sent unless L5_PUBLISH_ENABLED is "true" or "1"; with it on the log's
slots decide PUBLISH, evidence alone, or nothing (a different served figure is left for review), and derived rows
become derivations only with served inputs. Production never sets the flag. Every observation and event ID is
SYNTHETIC."""
import pytest

from kpi_extractor.evidence import evidence_problem
from kpi_extractor.ops.control import ControlError
from kpi_extractor.ops.slots import SlotBook, basis_name, definition_name
from kpi_extractor.steps import publish as step
from tests.ops.test_publication_v2 import COMPANY, fixture, registration, reprinted, typed

ON = {"L5_PUBLISH_ENABLED": "true"}
H1_EVENT, H1_OBS = "00000000-0000-4000-8000-0000000000a1", "obs_synthetic_h1"


def slot(**change) -> dict:
    base = {"company_id": COMPANY, "group_key": "segments", "kpi_key": "europe", "fiscal_year": "2026", "fiscal_period": "Q2",
            "basis_ref": "basis:co_fixture:segments:1", "head_event_id": "00000000-0000-4000-8000-0000000000b1",
            "head_type": "PUBLISH", "observation_id": "obs_synthetic_europe", "value": "10240000000", "unit": "currency",
            "currency": "USD", "definition_ref": "def:co_fixture:segments:europe:1"}
    return {**base, **change}


class Control:
    """The control plane as the extractor sees it: `l5_slots` (read-only) and `publish`, which commits every event and
    answers with synthetic IDs the way publication.publish does."""
    run_id = "run-fixture-1"

    def __init__(self, slots=(), defaults=(), fail: bool = False, company: bool = True):
        self.calls, self.fail, self.events = [], fail, 0
        self.answer = {"slots": list(slots), "basis_defaults": list(defaults)}
        if company and not slots and not defaults:
            self.answer["company_id"] = COMPANY  # proposed: the run's company even before anything is served

    def call(self, operation, **payload):
        self.calls.append((operation, payload))
        if operation == "l5_slots":
            return self.answer
        if operation != "publish":
            return {}  # the v1 operations (store, ...)
        if self.fail:
            raise ControlError("publish failed (403): publication not enabled")
        request = payload["request"]
        refs = {o["ref"]: f"obs_synthetic_{o['kpi_key']}_{o['fiscal_period']}" for o in request.get("observations", [])}
        events = []
        for event in request.get("events", []):
            self.events += 1
            events.append({"event_id": f"00000000-0000-4000-8000-{self.events:012d}", "index": len(events) + 1,
                           "type": event["type"], "observation_id": refs.get(event["observation"], event["observation"])})
        return {"result": {"outcome": "committed", "events": events, "observations": refs}}

    def published(self) -> list[dict]:
        return [payload["request"] for operation, payload in self.calls if operation == "publish"]


def row(**change) -> dict:
    base = {"symbol": "FIX", "group_key": "segments", "kpi_key": "europe", "fiscal_year": "2026", "fiscal_period": "Q2",
            "period_end": "2026-06-27", "group_label": "Segments", "kpi_label": "Europe", "unit": "currency",
            "currency": "USD", "value": 10240000000.0, "method": "ai", "validation_status": "verified",
            "source_accession": "0000000000-26-000002", "filed_at": "2026-07-30"}
    return {**base, **change}


def reading(**change) -> step.EvidencedReading:
    return step.EvidencedReading(row=row(**change), evidence=(typed(fixture("valid_table")),), documents=(registration(),))


def publish(control, readings, **kw):
    return step.publish_readings(control, readings, run_id="run-fixture-1", job="extract:FIX", env=kw.pop("env", ON),
                                 log=kw.pop("log", lambda *_: None), **kw)


@pytest.mark.parametrize("value, on", [("true", True), ("1", True), ("TRUE", False), ("yes", False), ("", False), (None, False)])
def test_only_true_or_1_switches_it_on(value, on):
    assert step.publish_enabled({} if value is None else {"L5_PUBLISH_ENABLED": value}) is on


def test_with_the_flag_off_nothing_is_read_built_or_sent():
    control = Control()
    assert publish(control, [reading()], env={}, derived=[row(method="derived")]) == []
    assert control.calls == []


def test_a_slot_never_served_gets_a_publish_named_by_the_series_convention():
    control = Control()
    outcomes = publish(control, [reading(), reading(kpi_key="asia", kpi_label="Asia")])
    assert [operation for operation, _ in control.calls] == ["l5_slots", "publish"]
    assert [o["status"] for o in outcomes] == ["sent"]
    (request,) = control.published()
    assert [(o["kpi_key"], o["basis_ref"], o["definition_ref"]) for o in request["observations"]] == [
        ("europe", basis_name(COMPANY, "segments"), definition_name(COMPANY, "segments", "europe")),
        ("asia", "basis:co_fixture:segments:1", "def:co_fixture:segments:asia:1")]
    assert [(e["type"], e["predecessor_event_id"]) for e in request["events"]] == [("PUBLISH", None), ("PUBLISH", None)]
    assert request["source_documents"] == [registration()] and request["actor"]["kind"] == "extractor"
    assert all(evidence_problem(e) is None for o in request["observations"] for e in o["evidence"])


def test_the_served_same_figure_gets_the_evidence_alone():
    control = Control([slot()])
    publish(control, [reading()])
    (request,) = control.published()
    assert "events" not in request and request["evidence"][0]["observation"] == "obs_synthetic_europe"


def test_a_different_served_figure_is_logged_and_left_for_review():
    control, logged = Control([slot(value="10200000000")]), []
    outcomes = publish(control, [reading()], log=logged.append)
    assert control.published() == [] and outcomes[0]["status"] == "nothing"
    assert "left for review" in logged[0]


def test_a_withdrawn_slot_is_republished_after_its_withdrawal():
    head = slot(head_type="WITHDRAW", observation_id=None, value=None)
    control = Control([head])
    publish(control, [reading()])
    (event,) = control.published()[0]["events"]
    assert (event["reason_code"], event["predecessor_event_id"], event["related_event_ids"]) == (
        "republish", head["head_event_id"], [head["head_event_id"]])


def test_a_legacy_series_keeps_its_references_and_the_periods_default_basis():
    legacy = slot(fiscal_period="Q1", basis_ref="legacy:unknown", definition_ref="legacy:unknown")
    defaults = [{"company_id": COMPANY, "group_key": "segments", "fiscal_year": "2026", "fiscal_period": "Q2",
                 "basis_ref": "legacy:unknown"}]
    control = Control([legacy], defaults)
    publish(control, [reading()])
    (obs,) = control.published()[0]["observations"]
    assert (obs["basis_ref"], obs["definition_ref"]) == ("legacy:unknown", "legacy:unknown")


def test_only_figures_v1_stored_as_verified_with_the_same_value_are_published():
    control = Control()
    stored = {("segments", "europe", "2026", "Q2"): row(validation_status="needs_review"),
              ("segments", "asia", "2026", "Q2"): row(kpi_key="asia", value=1.0)}
    readings = [reading(), reading(kpi_key="asia"), reading(kpi_key="latam", validation_status="needs_review")]
    assert publish(control, readings, stored=stored) == [] and control.calls == []


def test_without_the_companys_id_nothing_is_sent():
    control = Control(company=False)
    assert publish(control, [reading()])[0]["reason"] == "company_id unknown"
    assert [operation for operation, _ in control.calls] == ["l5_slots"]


def test_a_refused_request_is_reported_and_a_control_plane_failure_never_fails_the_run():
    partial = step.EvidencedReading(row=row(), evidence=(typed({**fixture("valid_table"), "completeness": "partial"}),),
                                    documents=(registration(),))
    control = Control()
    assert publish(control, [partial])[0]["status"] == "refused" and control.published() == []
    failing = Control(fail=True)
    outcome = publish(failing, [reading()])[0]
    assert outcome["status"] == "failed" and "403" in outcome["reason"]


# --- derived rows ------------------------------------------------------------------------------------------------------

def year_row(**change) -> dict:
    return row(**{"fiscal_period": "FY", "period_end": "2026-12-31", "value": 20000000000.0, **change})


def h2_row(value=9760000000.0, **change) -> dict:
    return row(**{"fiscal_period": "H2", "period_end": "2026-12-31", "value": value, "method": "derived",
                  "locator": {"derived_as": "FY - H1", "fy": 20000000000.0, "h1": 10240000000.0}, **change})


def served_h1(**change) -> dict:
    return slot(**{"fiscal_period": "H1", "head_event_id": H1_EVENT, "observation_id": H1_OBS, "available_at": "2026-07-30",
                   "available_precision": "date", "available_confidence": "source", **change})


def year_reading(**change) -> step.EvidencedReading:
    return step.EvidencedReading(row=year_row(**change), evidence=(typed(reprinted(fixture("valid_table"), "20,000")),),
                                 documents=(registration(),))


def test_h2_becomes_a_derivation_of_the_year_published_beside_it_and_the_served_h1():
    control = Control([served_h1()])
    publish(control, [year_reading()], derived=[h2_row()])
    (request,) = control.published()
    assert [(o["fiscal_period"], o["value"]) for o in request["observations"]] == [("FY", "20000000000"), ("H2", "9760000000")]
    derived = request["observations"][1]["evidence"][0]
    assert derived["kind"] == "derivation" and evidence_problem(derived) is None
    inputs = {i["name"]: (i["observation_id"], i["event_id"]) for i in derived["locator"]["inputs"]}
    assert inputs == {"FY": ("o1", "#1"), "H1": (H1_OBS, H1_EVENT)}
    assert derived["locator"]["rounding"] == "2" and derived["source_published_at"] == "2026-07-30T21:05:00Z"
    assert [e["type"] for e in request["events"]] == ["PUBLISH", "PUBLISH"]


@pytest.mark.parametrize("h1, derived_row, why", [
    (served_h1(available_at=None), h2_row(), "available_at"),       # the log says nothing of when H1 became public
    (None, h2_row(), "inputs not served: H1"),
    (served_h1(), h2_row(value=9000000000.0), "the rule gives"),     # never a figure the rule does not reproduce
    (served_h1(), row(fiscal_period="Q4", method="derived", locator={"fy": 1.0, "nine_months": 1.0}), "no served inputs"),
])
def test_a_derived_row_without_named_inputs_stays_v1_only(h1, derived_row, why):
    control, logged = Control([h1] if h1 else [slot()]), []
    outcome = publish(control, [year_reading()], derived=[derived_row], log=logged.append)[0]
    assert [o["fiscal_period"] for o in control.published()[0]["observations"]] == ["FY"]
    assert any(why in note for note in outcome["skipped"]) and any(why in line for line in logged)


def test_an_earlier_filings_committed_figure_is_an_input_of_a_later_one():
    """Two filings in one run: the 10-K's FY is published first, its committed event recorded in the book, and the
    later filing's derived H2 names it by its event ID."""
    control = Control([served_h1()])
    publish(control, [year_reading(filed_at="2027-02-01", source_accession="acc-10k")],
            derived=[h2_row(filed_at="2027-03-01", source_accession="acc-later")])
    first, second = control.published()
    derived = second["observations"][0]["evidence"][0]
    fy = next(i for i in derived["locator"]["inputs"] if i["name"] == "FY")
    assert (fy["observation_id"], fy["event_id"]) == ("obs_synthetic_europe_FY", "00000000-0000-4000-8000-000000000001")


def test_the_book_decides_from_the_answer():
    book = SlotBook({"result": {"slots": [slot()], "basis_defaults": []}})
    assert book.company_id == COMPANY and book.decide(COMPANY, row()).action == "add"
    assert book.decide(COMPANY, row(value=1.0)).action == "skip"
    assert book.decide(COMPANY, row(fiscal_period="Q3")).action == "publish"


def test_the_pipeline_step_reads_slots_once_and_is_off_by_default(monkeypatch):
    monkeypatch.delenv("L5_PUBLISH_ENABLED", raising=False)

    class Pipeline(step.L5Publish):
        symbol, log = "FIX", print
        _l5_company = None

        def __init__(self):
            self.control, self.values, self.evidenced = Control(), {("segments", "europe", "2026", "Q2"): row()}, [reading()]

    pipeline = Pipeline()
    pipeline._l5_start({"cik": 1})
    assert pipeline._publish_l5() == [] and pipeline.control.calls == []
    monkeypatch.setenv("L5_PUBLISH_ENABLED", "1")
    pipeline._l5_start({"cik": 1})
    assert pipeline._l5_company == (COMPANY, "1")
    assert [o["status"] for o in pipeline._publish_l5()] == ["sent"]
    assert [operation for operation, _ in pipeline.control.calls] == ["l5_slots", "publish"]


# --- references for a new period (owner ruling 2026-12-05) -------------------------------------------------------------

def test_a_new_period_continues_the_references_its_series_already_uses():
    book = SlotBook({"slots": [slot(fiscal_year="2025", fiscal_period="Q4", basis_ref="legacy:unknown",
                                    definition_ref="legacy:unknown"),
                               slot(fiscal_year="2026", fiscal_period="Q1", basis_ref="legacy:unknown",
                                    definition_ref="legacy:unknown", head_type="WITHDRAW", observation_id=None, value=None)],
                     "basis_defaults": []})
    decision = book.decide(COMPANY, row(fiscal_period="Q3"))
    assert (decision.action, decision.basis_ref, decision.definition_ref) == ("publish", "legacy:unknown", "legacy:unknown")


def test_the_latest_period_of_a_series_gives_its_references_and_a_recorded_default_wins():
    book = SlotBook({"slots": [slot(fiscal_year="2025", fiscal_period="Q4", basis_ref="legacy:unknown",
                                    definition_ref="legacy:unknown"),
                               slot(fiscal_year="2026", fiscal_period="Q1", basis_ref="basis:co_fixture:segments:2",
                                    definition_ref="def:co_fixture:segments:europe:2")],
                     "basis_defaults": [{"company_id": COMPANY, "group_key": "segments", "fiscal_year": "2026",
                                         "fiscal_period": "Q3", "basis_ref": "basis:co_fixture:segments:3"}]})
    assert book.basis_of(COMPANY, row(fiscal_period="Q2")) == "basis:co_fixture:segments:2"
    assert book.definition_of(COMPANY, row(fiscal_period="Q2"), "basis:co_fixture:segments:2") == "def:co_fixture:segments:europe:2"
    assert book.basis_of(COMPANY, row(fiscal_period="Q3")) == "basis:co_fixture:segments:3"


def test_only_a_series_with_nothing_in_the_log_gets_new_references():
    book = SlotBook({"slots": [slot(kpi_key="asia", basis_ref="legacy:unknown", definition_ref="legacy:unknown")],
                     "basis_defaults": []})
    decision = book.decide(COMPANY, row(kpi_key="latam"))
    assert (decision.basis_ref, decision.definition_ref) == ("basis:co_fixture:segments:1", "def:co_fixture:segments:latam:1")
