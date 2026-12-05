"""The flag-gated way to L5 (kpi_extractor/steps/publish.py, publish_derived.py, ops/slots.py) through a fake control
plane that answers `l5_slots` and `publish`. Nothing is read, built or sent unless L5_PUBLISH_ENABLED is "true" or "1";
with it on the log's slots decide PUBLISH, evidence alone (only on a stated continuity basis, contract v2 section 8.2),
or a hold (a different served figure, a series continued without an owner mapping or its XBRL identity), and derived
rows become derivations only with served or supporting inputs. Every reading gets an outcome. Production never sets the
flag. Every observation and event ID is SYNTHETIC."""
from dataclasses import replace

import pytest

from kpi_extractor.evidence import evidence_problem
from kpi_extractor.ops.control import ControlError
from kpi_extractor.ops.slots import SlotBook, basis_ref_for, definition_ref_for
from kpi_extractor.steps import publish as step
from kpi_extractor.steps.publish_derived import DerivedReading
from tests.ops.test_publication_v2 import COMPANY, fixture, registration, reprinted, typed

MAP = "sources:spec3:segments.europe@0123456789abcdef"  # the active owner spec's mapping of segments.europe (SYNTHETIC)
MAPPINGS = [{"company_id": COMPANY, "line": "segments.europe", "mapping_ref": MAP}]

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
        self.answer = {"slots": list(slots), "basis_defaults": list(defaults), "owner_mappings": MAPPINGS}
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


def reading(mapping_ref: str | None = None, **change) -> step.EvidencedReading:
    return step.EvidencedReading(row=row(**change), evidence=(replace(typed(fixture("valid_table")), mapping_ref=mapping_ref),),
                                 documents=(registration(),))


def decisions(results) -> list[tuple]:
    return [(o["slot"], o["decision"], o["reason"]) for o in step.outcomes_of(results)]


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
        ("europe", basis_ref_for(COMPANY, "segments"), definition_ref_for(COMPANY, "segments", "europe")),
        ("asia", "basis:co_fixture:segments:1", "def:co_fixture:segments:asia:1")]
    assert [(e["type"], e["predecessor_event_id"]) for e in request["events"]] == [("PUBLISH", None), ("PUBLISH", None)]
    assert request["source_documents"] == [registration()] and request["actor"]["kind"] == "extractor"
    assert all(evidence_problem(e) is None for o in request["observations"] for e in o["evidence"])


def test_the_served_same_figure_gets_the_evidence_alone_only_on_the_same_owner_mapping():
    control = Control([slot(xbrl_identity=None, mapping_refs=[MAP])])
    results = publish(control, [reading(MAP)])
    (request,) = control.published()
    assert "events" not in request and request["evidence"][0]["observation"] == "obs_synthetic_europe"
    assert request["evidence"][0]["continuity"] == {"basis": "mapping"}
    assert decisions(results) == [("segments.europe.2026.Q2", "evidence_added", "mapping")]


XBRL_HELD = {"xbrl_identity": {"concept": "us-gaap:OperatingIncomeLoss",
                                "dimensions": {"us-gaap:StatementBusinessSegmentsAxis": "aapl:AmericasSegmentMember"},
                                "period": {"start": "2026-03-29", "end": "2026-06-27"}},
             "mapping_refs": []}


def xbrl_reading(**locator) -> step.EvidencedReading:
    e = fixture("valid_xbrl")
    e = {**e, "locator": {**e["locator"], **locator}}
    return step.EvidencedReading(row=row(kpi_key="americas", value=21701000000.0), evidence=(typed(e),),
                                 documents=(registration(),))


def xbrl_slot(**change) -> dict:
    return slot(**{"kpi_key": "americas", "value": "21701000000", "observation_id": "obs_synthetic_americas",
                   **XBRL_HELD, **change})


def test_the_served_same_figure_gets_an_xbrl_fact_of_the_same_concept_and_dimensions():
    control = Control([xbrl_slot()])
    reading_ = xbrl_reading(period={"start": "2026-03-29", "end": "2026-06-27"})
    results = publish(control, [reading_])
    (request,) = control.published()
    assert request["evidence"][0]["continuity"] == {"basis": "xbrl_fact"}
    assert decisions(results) == [("segments.americas.2026.Q2", "evidence_added", "xbrl_fact")]


@pytest.mark.parametrize("why, held, reading_", [
    ("no evidence identity in l5_slots", None, lambda: xbrl_reading(period={"start": "2026-03-29", "end": "2026-06-27"})),
    ("legacy only: nothing native held", {"xbrl_identity": None, "mapping_refs": []}, lambda: xbrl_reading(period={"start": "2026-03-29", "end": "2026-06-27"})),
    ("another XBRL context (dimensions)", XBRL_HELD, lambda: xbrl_reading(
        period={"start": "2026-03-29", "end": "2026-06-27"},
        dimensions={"us-gaap:StatementBusinessSegmentsAxis": "aapl:EuropeSegmentMember"})),
    ("another concept (metric)", XBRL_HELD, lambda: xbrl_reading(period={"start": "2026-03-29", "end": "2026-06-27"},
                                                                  concept="us-gaap:Revenues")),
    ("another period (a year-ago fact)", XBRL_HELD, lambda: xbrl_reading(period={"start": "2025-03-30", "end": "2025-06-28"})),
    ("the nine months ending the same day (another start)", XBRL_HELD,
     lambda: xbrl_reading(period={"start": "2025-09-28", "end": "2026-06-27"})),
    ("l5_slots names no period of the served fact", {"xbrl_identity": {k: v for k, v in XBRL_HELD["xbrl_identity"].items()
                                                                     if k != "period"}, "mapping_refs": []},
     lambda: xbrl_reading(period={"start": "2026-03-29", "end": "2026-06-27"})),
    ("a table printing the same figure", XBRL_HELD, lambda: step.EvidencedReading(
        row(kpi_key="americas", value=21701000000.0), (typed(reprinted(fixture("valid_table"), "21,701")),),
        documents=(registration(),))),
    ("another series' mapping", {"xbrl_identity": None, "mapping_refs": ["sources:spec3:segments.asia@0"]},
     lambda: step.EvidencedReading(row(kpi_key="americas", value=21701000000.0),
                                   (replace(typed(reprinted(fixture("valid_table"), "21,701")),
                                            mapping_ref="sources:spec3:segments.asia@0"),), documents=(registration(),))),
])
def test_equal_value_unit_and_currency_never_attach_evidence(why, held, reading_):
    """B.1: the slot serves exactly the reading's value, unit and currency; without a stated continuity basis the
    reading is held, nothing is sent, and the outcome says so."""
    control, logged = Control([xbrl_slot(**held) if held is not None else
                               {k: v for k, v in xbrl_slot().items() if k not in XBRL_HELD}]), []
    results = publish(control, [reading_()], log=logged.append)
    assert control.published() == [], why
    assert decisions(results) == [("segments.americas.2026.Q2", "held", "attachment_unestablished")]
    assert any("attachment_unestablished" in line for line in logged)


def test_a_different_served_figure_is_held_for_review():
    control, logged = Control([slot(value="10200000000")]), []
    results = publish(control, [reading(MAP)], log=logged.append)
    assert control.published() == [] and results[0]["status"] == "nothing"
    assert decisions(results) == [("segments.europe.2026.Q2", "held", "served_figure_differs")]
    assert "left for review" in logged[0]


def test_a_withdrawn_slot_is_republished_after_its_withdrawal_on_the_series_mapping():
    head = slot(head_type="WITHDRAW", observation_id=None, value=None)
    control = Control([head])
    publish(control, [reading(MAP)])
    (event,) = control.published()[0]["events"]
    assert (event["reason_code"], event["predecessor_event_id"], event["related_event_ids"]) == (
        "republish", head["head_event_id"], [head["head_event_id"]])
    unmapped = Control([head])
    assert decisions(publish(unmapped, [reading()])) == [("segments.europe.2026.Q2", "held", "continuity_unestablished")]
    assert unmapped.published() == []


def test_a_legacy_series_continues_only_through_an_owner_mapping_keeping_its_references():
    legacy = slot(fiscal_period="Q1", basis_ref="legacy:unknown", definition_ref="legacy:unknown")
    defaults = [{"company_id": COMPANY, "group_key": "segments", "fiscal_year": "2026", "fiscal_period": "Q2",
                 "basis_ref": "legacy:unknown"}]
    control = Control([legacy], defaults)
    publish(control, [reading(MAP)])
    (obs,) = control.published()[0]["observations"]
    assert (obs["basis_ref"], obs["definition_ref"]) == ("legacy:unknown", "legacy:unknown")
    for other in (None, "sources:spec3:segments.asia@0123456789abcdef"):   # no mapping, or another series' mapping
        held = Control([legacy], defaults)
        results = publish(held, [reading(other)])
        assert held.published() == [] and decisions(results)[0][1:] == ("held", "continuity_unestablished")
        assert "legacy-only" in step.outcomes_of(results)[0]["detail"]


def test_a_new_period_of_a_series_continues_on_its_xbrl_identity():
    earlier = xbrl_slot(fiscal_period="Q1", observation_id="obs_synthetic_q1")
    control = Control([earlier])
    results = publish(control, [xbrl_reading(period={"start": "2026-03-29", "end": "2026-06-27"})])
    assert decisions(results) == [("segments.americas.2026.Q2", "published", "")]
    other = Control([earlier])
    results = publish(other, [xbrl_reading(period={"start": "2026-03-29", "end": "2026-06-27"}, concept="us-gaap:Revenues")])
    assert decisions(results)[0][1:] == ("held", "continuity_unestablished") and other.published() == []



def test_a_new_period_continues_only_on_a_fact_whose_span_is_the_observations():
    """The same concept, dimensions, value and end, but a nine-month span for a quarter: never the quarter's fact."""
    earlier = xbrl_slot(fiscal_period="Q1", observation_id="obs_synthetic_q1")
    control = Control([earlier])
    results = publish(control, [xbrl_reading(period={"start": "2025-09-28", "end": "2026-06-27"})])
    assert decisions(results)[0][1:] == ("held", "continuity_unestablished") and control.published() == []


@pytest.mark.parametrize("period, row_change, fits", [
    ({"start": "2026-03-29", "end": "2026-06-27"}, {}, True),
    ({"start": "2025-09-28", "end": "2026-06-27"}, {}, False),
    ({"start": "2025-09-28", "end": "2026-06-27"}, {"fiscal_period": "9M"}, True),
    ({"start": "2025-12-28", "end": "2026-06-27"}, {"fiscal_period": "H1"}, True),
    ({"start": "2025-06-29", "end": "2026-06-27"}, {"fiscal_period": "FY"}, True),
    ({"instant": "2026-06-27"}, {}, True),
    ({"instant": "2026-06-26"}, {}, False),
    ({"start": "2026-03-29", "end": "2026-06-26"}, {}, False),
])
def test_an_xbrl_period_fits_the_observations_fiscal_period(period, row_change, fits):
    from kpi_extractor.ops.slots import period_fits
    assert period_fits(period, row(**row_change)) is fits


def test_relationship_continuity_names_the_exact_decision():
    """Owner Decision 1 (2026-12-05): the extractor may state relationship continuity, always with the exact decision's
    reference (the backend checks the record against it); a bare or malformed reference is refused here."""
    from kpi_extractor.ops.publication import PublicationBuildError, PublicationRequest
    request = PublicationRequest(run_id="r", job="j", filing="f")
    request.add_evidence("obs_synthetic", typed(fixture("valid_table")), {"basis": "relationship", "ref": "00000000-0000-4000-8000-000000000001"})
    for bad in ({"basis": "relationship"}, {"basis": "relationship", "ref": "rel-1"}, {"basis": "mapping", "ref": "sources:spec1:x@ab"},
                {"basis": "same_value"}):
        with pytest.raises(PublicationBuildError):
            request.add_evidence("obs_synthetic", typed(fixture("valid_table")), bad)
    request.add_evidence("obs_synthetic", typed(fixture("valid_table")), {"basis": "mapping", "ref": "map_" + "0" * 32})
    with pytest.raises(PublicationBuildError):
        request.publish("o1", continuity={"kind": "relationship", "ref": "nope"})

def test_figures_v1_did_not_store_as_verified_with_the_same_value_are_reported_v1_only():
    control = Control()
    stored = {("segments", "europe", "2026", "Q2"): row(validation_status="needs_review"),
              ("segments", "asia", "2026", "Q2"): row(kpi_key="asia", value=1.0)}
    readings = [reading(), reading(kpi_key="asia"), reading(kpi_key="latam", validation_status="needs_review")]
    results = publish(control, readings, stored=stored)
    assert control.calls == []
    assert {(o["slot"], o["decision"], o["reason"]) for o in step.outcomes_of(results)} == {
        ("segments.europe.2026.Q2", "v1_only", "not_stored_verified"), ("segments.asia.2026.Q2", "v1_only", "not_stored_verified"),
        ("segments.latam.2026.Q2", "v1_only", "not_stored_verified")}


def test_without_the_companys_id_nothing_is_sent():
    control = Control(company=False)
    results = publish(control, [reading()])
    assert results[0]["reason"] == "company_id unknown"
    assert [operation for operation, _ in control.calls] == ["l5_slots"]
    assert decisions(results) == [("segments.europe.2026.Q2", "refused", "company_unknown")]


def test_a_partial_reading_is_held_alone_and_a_control_plane_failure_never_fails_the_run():
    partial = step.EvidencedReading(row=row(kpi_key="asia"), evidence=(typed({**fixture("valid_table"), "completeness": "partial"}),),
                                    documents=(registration(),))
    control = Control()
    results = publish(control, [partial, reading()])
    (request,) = control.published()            # the partial reading never refuses its batch
    assert [o["kpi_key"] for o in request["observations"]] == ["europe"]
    assert set(decisions(results)) == {("segments.asia.2026.Q2", "v1_only", "evidence_partial"),
                                       ("segments.europe.2026.Q2", "published", "")}
    failing = Control(fail=True)
    outcome = publish(failing, [reading()])[0]
    assert outcome["status"] == "failed" and "403" in outcome["reason"]
    assert decisions([outcome]) == [("segments.europe.2026.Q2", "refused", "control_refused")]


@pytest.mark.parametrize("currencies, decision", [
    (None, "published"),                                        # not known here: the backend decides "$" itself
    ({"0000000000-26-000002": "USD"}, "published"),
    ({"0000000000-26-000002": "CAD"}, "held"),                  # "$" in a Canadian dollar filing is no US dollar
    ({"0000000000-26-000002": None}, "held"),                   # the filing names no reporting currency
])
def test_a_bare_dollar_sign_is_judged_by_the_filings_reporting_currency(currencies, decision):
    control = Control()
    results = publish(control, [reading()], filing_currencies=currencies)
    assert step.outcomes_of(results)[0]["decision"] == decision
    if decision == "held":
        assert step.outcomes_of(results)[0]["reason"] == "currency_or_measure" and control.published() == []


def test_coverage_summary_counts_each_path():
    control = Control()
    partial = step.EvidencedReading(row=row(kpi_key="asia", method="xbrl", locator={"concept": "x"}),
                                    evidence=(typed({**fixture("valid_table"), "completeness": "partial"}),))
    results = publish(control, [reading(locator={"table": "T1", "row": 3, "col": 2}), partial],
                      derived=[row(kpi_key="nine", fiscal_period="Q4", method="derived",
                                   locator={"derived_as": "year less its first nine months"})])
    summary = step.coverage_summary(step.outcomes_of(results))
    assert summary["ai_table"] == {"readings": 1, "evidence_complete": 1, "reopened": 1, "request_built": 1,
                                   "decisions": {"published": 1}, "reasons": {}}
    assert summary["xbrl"]["decisions"] == {"v1_only": 1} and summary["xbrl"]["reasons"] == {"evidence_partial": 1}
    assert summary["fy_less_9m"]["decisions"] == {"v1_only": 1}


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
    return step.EvidencedReading(row=year_row(**change), evidence=(replace(typed(reprinted(fixture("valid_table"), "20,000")),
                                                                           mapping_ref=MAP),),
                                 documents=(registration(),))


def test_h2_becomes_a_derivation_of_the_year_published_beside_it_and_the_served_h1():
    control = Control([served_h1()])
    publish(control, [year_reading()], derived=[DerivedReading(h2_row(), mapping_ref=MAP)])
    (request,) = control.published()
    assert [(o["fiscal_period"], o["value"]) for o in request["observations"]] == [("FY", "20000000000"), ("H2", "9760000000")]
    derived = request["observations"][1]["evidence"][0]
    assert derived["kind"] == "derivation" and evidence_problem(derived) is None and derived["mapping_ref"] == MAP
    inputs = {i["name"]: (i["observation_id"], i["event_id"]) for i in derived["locator"]["inputs"]}
    assert inputs == {"FY": ("o1", "#1"), "H1": (H1_OBS, H1_EVENT)}
    assert derived["locator"]["rounding"] == "2" and derived["source_published_at"] == "2026-07-30T21:05:00Z"
    assert [e["type"] for e in request["events"]] == ["PUBLISH", "PUBLISH"]


def test_a_period_rule_derivation_continues_its_series_without_a_mapping():
    """Contract v2 section 8.7: a reproducible derivation by a period rule continues its series (its inputs are the
    series' own periods)."""
    control = Control([served_h1()])
    results = publish(control, [year_reading()], derived=[h2_row()])
    assert [o["fiscal_period"] for o in control.published()[0]["observations"]] == ["FY", "H2"]
    assert ("segments.europe.2026.H2", "published", "") in decisions(results)


@pytest.mark.parametrize("h1, derived_row, why", [
    (served_h1(available_at=None), h2_row(), "available_at"),       # the log says nothing of when H1 became public
    (None, h2_row(), "input H1 is neither served"),
    (served_h1(), h2_row(value=9000000000.0), "the rule gives"),     # never a figure the rule does not reproduce
    (served_h1(), row(fiscal_period="Q4", method="derived", locator={"fy": 1.0, "nine_months": 1.0}), "neither served"),
    (served_h1(), row(fiscal_period="Q3", method="derived", locator={"derived_as": "something else"}), "has no rule"),
])
def test_a_derived_row_without_named_inputs_stays_v1_only(h1, derived_row, why):
    control, logged = Control([h1] if h1 else [slot()]), []
    outcome = publish(control, [year_reading()], derived=[DerivedReading(derived_row, mapping_ref=MAP)],
                      log=logged.append)[0]
    assert [o["fiscal_period"] for o in control.published()[0]["observations"]] == ["FY"]
    assert any(why in note for note in outcome["skipped"]) and any(why in line for line in logged)
    (derived,) = [o for o in outcome["outcomes"] if o["slot"] != "segments.europe.2026.FY"]
    assert derived["decision"] in ("v1_only", "held") and not derived["in_request"]


def test_an_earlier_filings_committed_figure_is_an_input_of_a_later_one():
    """Two filings in one run: the 10-K's FY is published first, its committed event recorded in the book, and the
    later filing's derived H2 names it by its event ID."""
    control = Control([served_h1()])
    publish(control, [year_reading(filed_at="2027-02-01", source_accession="acc-10k")],
            derived=[DerivedReading(h2_row(filed_at="2027-03-01", source_accession="acc-later"), mapping_ref=MAP)])
    first, second = control.published()
    derived = second["observations"][0]["evidence"][0]
    fy = next(i for i in derived["locator"]["inputs"] if i["name"] == "FY")
    assert (fy["observation_id"], fy["event_id"]) == ("obs_synthetic_europe_FY", "00000000-0000-4000-8000-000000000001")


def test_the_book_decides_from_the_answer():
    book = SlotBook({"result": {"slots": [slot(xbrl_identity=None, mapping_refs=[MAP])], "basis_defaults": [],
                                "owner_mappings": MAPPINGS}})
    evidence = (replace(typed(fixture("valid_table")), mapping_ref=MAP),)
    assert book.company_id == COMPANY and book.decide(COMPANY, row(), evidence).action == "add"
    assert book.decide(COMPANY, row(), (typed(fixture("valid_table")),)).reason == "attachment_unestablished"
    assert book.decide(COMPANY, row(value=1.0), evidence).reason == "served_figure_differs"
    assert book.decide(COMPANY, row(fiscal_period="Q3"), evidence).action == "publish"
    assert book.decide(COMPANY, row(fiscal_period="Q3"), ()).reason == "continuity_unestablished"
    assert book.decide(COMPANY, row(kpi_key="new"), ()).action == "publish"          # a new series needs none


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
    assert [o["decision"] for o in pipeline.l5_outcomes] == ["published"]


# --- references for a new period (owner ruling 2026-12-05) -------------------------------------------------------------

def test_a_new_period_continues_the_references_its_series_already_uses():
    book = SlotBook({"slots": [slot(fiscal_year="2025", fiscal_period="Q4", basis_ref="legacy:unknown",
                                    definition_ref="legacy:unknown"),
                               slot(fiscal_year="2026", fiscal_period="Q1", basis_ref="legacy:unknown",
                                    definition_ref="legacy:unknown", head_type="WITHDRAW", observation_id=None, value=None)],
                     "basis_defaults": [], "owner_mappings": MAPPINGS})
    decision = book.decide(COMPANY, row(fiscal_period="Q3"), (replace(typed(fixture("valid_table")), mapping_ref=MAP),))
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


def test_failing_readings_are_held_one_by_one_and_the_rest_of_the_filing_is_published():
    """AJG (Spica's replay): five bad records refused a request of 37. Each reading is checked alone before it joins:
    a printed value that is not the figure, a currency the record does not establish, an unregistered document."""
    good = [reading(kpi_key=f"line{n}") for n in range(4)]
    misprinted = reading(kpi_key="misprinted", value=10250000000.0)                       # prints 10,240
    no_currency = step.EvidencedReading(row(kpi_key="nocurrency"),
                                        (typed({**fixture("valid_table"), "unit_text": None}),), documents=(registration(),))
    unregistered = step.EvidencedReading(row(kpi_key="unregistered"),
                                         (replace(typed(fixture("valid_table")), document_ref="doc_" + "cd" * 32),))
    control = Control()
    results = publish(control, [*good, misprinted, no_currency, unregistered])
    (request,) = control.published()
    assert [o["kpi_key"] for o in request["observations"]] == ["line0", "line1", "line2", "line3"]
    held = {o["slot"].split(".")[1]: o["reason"] for o in step.outcomes_of(results) if o["decision"] == "held"}
    assert held == {"misprinted": "printed_value", "nocurrency": "currency_or_measure",
                    "unregistered": "evidence_refused"}
    assert results[0]["status"] == "sent"


def test_a_remainders_rows_share_its_group_and_basis_and_none_is_the_totals_series():
    from kpi_extractor.steps.publish_derived import cross_series_problem
    total = step.EvidencedReading(row(kpi_key="total"), (), role="supporting")
    part = step.EvidencedReading(row(kpi_key="asia"), (), role="supporting")
    assert cross_series_problem(DerivedReading(row(), {"TOTAL": total, "ROW1": part}), "basis:x") is None
    other = step.EvidencedReading(row(kpi_key="asia", group_key="regions"), (), role="supporting")
    assert "group regions" in cross_series_problem(DerivedReading(row(), {"TOTAL": total, "ROW1": other}), "basis:x")
    itself = step.EvidencedReading(row(kpi_key="total"), (), role="supporting")
    assert "TOTAL's own series" in cross_series_problem(DerivedReading(row(), {"TOTAL": total, "ROW1": itself}), "basis:x")
    elsewhere = step.EvidencedReading(row(kpi_key="asia"), (), basis_ref="basis:other", role="supporting")
    assert "basis basis:other" in cross_series_problem(DerivedReading(row(), {"TOTAL": total, "ROW1": elsewhere}), "basis:x")
