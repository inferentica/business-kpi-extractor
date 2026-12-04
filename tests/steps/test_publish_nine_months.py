"""A fourth quarter worked out as the year less its first nine months reaches L5 natively (contract v2 section 8.1): the
nine months, read with reproducible evidence from the Q3 report, are published in the same request as a supporting
observation (`role: "supporting"`, fiscal period `9M`, reason `calculation_input`), and the Q4 as a
`q4_from_fy_less_9m` derivation citing the year (`o<n>`/`#n` or its served IDs) and the nine months (`o<n>`/`#n`).
Both the owner refresh (owner/refresh.py `_fourth`) and the automated lane (domain/derive.py, steps/l5_evidence.py).

The documents are hand-written Inline XBRL (a 10-K and a Q3 10-Q of a made-up company) registered as fixture bytes;
every observation and event ID is SYNTHETIC. The v1 rows are byte-identical with capture on or off."""
import json
from dataclasses import replace
from datetime import date

import pandas as pd

from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.owner.resolve import facts_of
from kpi_extractor.sources.capture import CapturedFiling, capture_part
from kpi_extractor.steps import publish as step
from kpi_extractor.steps.l5_evidence import AutomatedEvidence
from kpi_extractor.steps.publish_derived import DerivedReading, owner_derived
from tests.owner.mappings import by_line, owner_mappings
from tests.owner.test_owner_refresh import SOURCES, _owner_row, _report, _stored
from tests.steps.test_publish_step import Control

COMPANY, CIK = "co_synthetic_fake", "1"
ON = {"L5_PUBLISH_ENABLED": "true"}
MAPPINGS = owner_mappings(COMPANY, {"version": 3, "sources": SOURCES})
SEG = "us-gaap:StatementBusinessSegmentsAxis"
FY_DAYS, NINE_DAYS = ("2026-01-01", "2026-12-31"), ("2026-01-01", "2026-09-30")


def inline(facts: list[tuple]) -> bytes:
    """An Inline XBRL document of (id, member or None, (start, end), value in millions) facts of us-gaap:Revenues."""
    contexts, body = [], []
    for fact_id, member, (start, end), millions in facts:
        segment = (f"<xbrli:segment><xbrldi:explicitMember dimension=\"{SEG}\">fake:{member}</xbrldi:explicitMember>"
                   "</xbrli:segment>") if member else ""
        contexts.append(f"<xbrli:context id=\"c-{fact_id}\"><xbrli:entity><xbrli:identifier scheme=\"http://www.sec.gov/CIK\">"
                        f"000000000{CIK}</xbrli:identifier>{segment}</xbrli:entity><xbrli:period><xbrli:startDate>{start}"
                        f"</xbrli:startDate><xbrli:endDate>{end}</xbrli:endDate></xbrli:period></xbrli:context>")
        body.append(f"<tr><td>{member or 'Total'}</td><td>$ <ix:nonFraction id=\"{fact_id}\" name=\"us-gaap:Revenues\" "
                    f"contextRef=\"c-{fact_id}\" unitRef=\"usd\" decimals=\"-6\" scale=\"6\">{millions:,}</ix:nonFraction>"
                    "</td></tr>")
    return ("<?xml version=\"1.0\" encoding=\"utf-8\"?><html xmlns=\"http://www.w3.org/1999/xhtml\" "
            "xmlns:ix=\"http://www.xbrl.org/2013/inlineXBRL\" xmlns:xbrli=\"http://www.xbrl.org/2003/instance\" "
            "xmlns:xbrldi=\"http://xbrl.org/2006/xbrldi\" xmlns:us-gaap=\"http://fasb.org/us-gaap/2025\" "
            "xmlns:fake=\"http://example.com/fake\" xmlns:iso4217=\"http://www.xbrl.org/2003/iso4217\"><body>"
            "<div style=\"display:none\"><ix:header><ix:resources>" + "".join(contexts) +
            "<xbrli:unit id=\"usd\"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit></ix:resources></ix:header>"
            "</div><p>(in millions)</p><table>" + "".join(body) + "</table></body></html>").encode()


def frame(facts: list[tuple]) -> pd.DataFrame:
    """The edgartools-like frame of the same facts (what the refresh's readers read)."""
    return pd.DataFrame([{"concept": "us-gaap:Revenues", "numeric_value": millions * 1e6, "period_type": "duration",
                          "period_start": start, "period_end": end, "context_ref": f"c-{fact_id}", "unit_ref": "usd",
                          "decimals": -6, "currency": "USD", "fact_id": fact_id, "value": str(millions * 1_000_000),
                          f"dim_{SEG.replace(':', '_')}": f"fake:{member}" if member else None,
                          "dim_us-gaap_StatementBusinessSegmentsAxis": f"fake:{member}" if member else None}
                         for fact_id, member, (start, end), millions in facts])


YEAR = [("y-t", None, FY_DAYS, 4000), ("y-a", "AlphaMember", FY_DAYS, 2400), ("y-b", "BetaMember", FY_DAYS, 1600)]
NINE = [("n-t", None, NINE_DAYS, 3000), ("n-a", "AlphaMember", NINE_DAYS, 1900), ("n-b", "BetaMember", NINE_DAYS, 1100)]
Q3 = _report()
ANNUAL = _report("acc-2026FY", date(2026, 12, 31), "10-K", date(2027, 2, 20))


def captured(ref, facts) -> CapturedFiling:
    raw = inline(facts)
    return CapturedFiling({"": capture_part(raw, prefix="", ref=ref, company_id=COMPANY, cik=CIK, document=f"{ref.accession}.htm",
                                            document_type=ref.form, url=ref.source_url, capture="fixture")})


def owner_plan(capture: bool, nine=NINE):
    stored = _stored() + [_owner_row("segments", k, "2026", "Q3", "2026-09-30", v) for k, v in (("alpha", 700.0), ("beta", 500.0))]
    facts = {ANNUAL.accession: facts_of(frame(YEAR)), Q3.accession: facts_of(frame(nine))}
    parts = {ANNUAL.accession: captured(ANNUAL, YEAR), Q3.accession: captured(Q3, nine)}
    refresh = OwnerRefresh("FAKE", {"model": "owner", "version": 3, "sources": SOURCES}, stored,
                           {Q3.accession: {"accession": Q3.accession, "status": "processed"}},
                           facts=lambda ref: facts[ref.accession], document=lambda ref: None,
                           capture=(lambda ref: parts[ref.accession]) if capture else None,
                           mappings=by_line(MAPPINGS))
    return refresh, refresh.plan([Q3, ANNUAL], [])


def owner_publish(slots=(), plan=None):
    refresh, plan = plan or owner_plan(True)
    readings = [step.EvidencedReading(row, (evidence,), documents=(source.payload(),) if source else (),
                                      path=step.path_of(row, True)) for row, evidence, source in refresh.evidenced(plan)]
    derived = owner_derived([row for row in plan.rows if row["method"] == "derived"], refresh.derived_inputs(plan))
    control = Control(list(slots))
    control.answer.update(company_id=COMPANY, owner_mappings=MAPPINGS)
    results = step.publish_readings(control, readings, run_id="run-synthetic", job="extract:FAKE", derived=derived,
                                    env=ON, log=lambda *_: None, owner=True)
    return control, results


def test_the_owner_refresh_publishes_the_nine_months_as_a_supporting_input_of_its_fourth_quarter():
    control, results = owner_publish()
    (request,) = control.published()
    obs = {(o["kpi_key"], o["fiscal_period"]): o for o in request["observations"]}
    assert set(obs) == {("alpha", "FY"), ("beta", "FY"), ("alpha", "9M"), ("beta", "9M"), ("alpha", "Q4"), ("beta", "Q4")}
    nine = obs[("alpha", "9M")]
    assert nine["role"] == "supporting" and nine["value"] == "1900000000" and nine["period_end"] == "2026-09-30"
    assert nine["evidence"][0]["kind"] == "xbrl" and nine["evidence"][0]["completeness"] == "reproducible"
    assert nine["evidence"][0]["accession"] == Q3.accession and nine["evidence"][0]["mapping_ref"].startswith(
        "sources:spec3:segments.alpha@")
    assert "role" not in obs[("alpha", "FY")] and "role" not in obs[("alpha", "Q4")]
    events = {e["observation"]: (position, e) for position, e in enumerate(request["events"], 1)}
    assert events[nine["ref"]][1]["reason_code"] == "calculation_input"
    derivation = obs[("alpha", "Q4")]["evidence"][0]
    assert derivation["kind"] == "derivation" and derivation["locator"]["rule"] == "q4_from_fy_less_9m"
    inputs = {i["name"]: i for i in derivation["locator"]["inputs"]}
    assert (inputs["FY"]["observation_id"], inputs["FY"]["event_id"]) == (
        obs[("alpha", "FY")]["ref"], f"#{events[obs[('alpha', 'FY')]['ref']][0]}")
    assert (inputs["9M"]["observation_id"], inputs["9M"]["event_id"]) == (nine["ref"], f"#{events[nine['ref']][0]}")
    assert (inputs["FY"]["value"], inputs["9M"]["value"], obs[("alpha", "Q4")]["value"]) == ("2400000000", "1900000000",
                                                                                            "500000000")
    assert derivation["mapping_ref"] == nine["evidence"][0]["mapping_ref"] and derivation["locator"]["rounding"] == "2"
    # availability is the latest input's: the 10-K's filing date, after the 10-Q's.
    assert derivation["source_published_at"] == derivation["locator"]["available_at"] == "2027-02-20"
    assert len(request["source_documents"]) == 2
    assert {(o["path"], o["role"], o["decision"]) for o in step.outcomes_of(results)} == {
        ("owner_xbrl", "served", "published"), ("owner_fy_less_9m", "supporting", "published"),
        ("owner_fy_less_9m", "served", "published")}


def test_the_v1_rows_are_byte_identical_with_capture_on_or_off():
    on, off = owner_plan(True)[1], owner_plan(False)[1]
    assert json.dumps(on.rows, sort_keys=True, default=str) == json.dumps(off.rows, sort_keys=True, default=str)
    assert off.derived == {} and off.evidence == {} and on.derived


def test_a_served_supporting_nine_months_with_the_same_figure_is_cited_not_published_again():
    served = {"company_id": COMPANY, "group_key": "segments", "kpi_key": "alpha", "fiscal_year": "2026",
              "fiscal_period": "9M", "basis_ref": f"basis:{COMPANY}:segments:1", "head_event_id": "00000000-0000-4000-8000-0000000009a1",
              "head_type": "PUBLISH", "observation_id": "obs_synthetic_alpha_9m", "value": "1900000000", "unit": "currency",
              "currency": "USD", "definition_ref": f"def:{COMPANY}:segments:alpha:1", "role": "supporting",
              "available_at": "2026-10-30", "available_precision": "date", "available_confidence": "source",
              "xbrl_identity": None, "mapping_refs": []}
    # The served 9M makes segments.alpha a recorded series: its new periods continue on the owner mapping.
    control, results = owner_publish([served])
    (request,) = control.published()
    assert ("alpha", "9M") not in {(o["kpi_key"], o["fiscal_period"]) for o in request["observations"]}
    q4 = next(o for o in request["observations"] if (o["kpi_key"], o["fiscal_period"]) == ("alpha", "Q4"))
    nine = next(i for i in q4["evidence"][0]["locator"]["inputs"] if i["name"] == "9M")
    assert (nine["observation_id"], nine["event_id"]) == ("obs_synthetic_alpha_9m", served["head_event_id"])


def test_a_corrected_nine_months_corrects_its_supporting_observation_and_the_fourth_quarter_in_one_batch():
    """The Q3 report read again gives alpha's nine months as 1,800 (the log serves 1,900 from that same report): the
    supporting observation is corrected (misread_value) and the Q4 derived from it corrected with input_corrected,
    naming the 9M's correction by `#n`."""
    nine = [NINE[0], ("n-a", "AlphaMember", NINE_DAYS, 1800), ("n-b", "BetaMember", NINE_DAYS, 1200)]
    base = {"company_id": COMPANY, "group_key": "segments", "fiscal_year": "2026", "basis_ref": f"basis:{COMPANY}:segments:1",
            "head_type": "PUBLISH", "unit": "currency", "currency": "USD", "available_at": "2026-10-30",
            "available_precision": "date", "available_confidence": "source"}
    served_nine = {**base, "kpi_key": "alpha", "fiscal_period": "9M", "head_event_id": "00000000-0000-4000-8000-0000000009a1",
                   "observation_id": "obs_synthetic_alpha_9m", "value": "1900000000", "role": "supporting",
                   "definition_ref": f"def:{COMPANY}:segments:alpha:1",
                   "xbrl_identity": {"concept": "us-gaap:Revenues", "dimensions": {SEG: "fake:AlphaMember"},
                                     "period": {"start": "2026-01-01", "end": "2026-09-30"}},
                   "mapping_refs": []}
    served_q4 = {**base, "kpi_key": "alpha", "fiscal_period": "Q4", "head_event_id": "00000000-0000-4000-8000-0000000004a1",
                 "observation_id": "obs_synthetic_alpha_q4", "value": "500000000", "definition_ref": f"def:{COMPANY}:segments:alpha:1",
                 "xbrl_identity": None, "mapping_refs": []}
    control, results = owner_publish([served_nine, served_q4], owner_plan(True, nine))
    (request,) = control.published()
    corrections = [(e["type"], e["reason_code"], e.get("replaces_observation_id"), e.get("related_event_ids"))
                   for e in request["events"] if e["type"] == "CORRECT"]
    fixed = next(n for n, e in enumerate(request["events"], 1) if e.get("replaces_observation_id") == "obs_synthetic_alpha_9m")
    assert corrections == [("CORRECT", "misread_value", "obs_synthetic_alpha_9m", None),
                           ("CORRECT", "input_corrected", "obs_synthetic_alpha_q4", [f"#{fixed}"])]
    q4 = next(o for o in request["observations"] if (o["kpi_key"], o["fiscal_period"]) == ("alpha", "Q4"))
    assert q4["value"] == "600000000"
    assert {v["observation"] for v in request["validity"]} == {"obs_synthetic_alpha_9m", "obs_synthetic_alpha_q4"}
    # beta's 9M is not served: a new supporting observation, and its Q4 a first publication.
    assert ("beta", "9M") in {(o["kpi_key"], o["fiscal_period"]) for o in request["observations"]}


def test_a_nine_months_served_from_another_document_with_another_figure_is_held():
    served_nine = {"company_id": COMPANY, "group_key": "segments", "kpi_key": "alpha", "fiscal_year": "2026",
                   "fiscal_period": "9M", "basis_ref": f"basis:{COMPANY}:segments:1", "head_type": "PUBLISH",
                   "head_event_id": "00000000-0000-4000-8000-0000000009a1", "observation_id": "obs_synthetic_alpha_9m",
                   "value": "1850000000", "unit": "currency", "currency": "USD", "role": "supporting",
                   "definition_ref": f"def:{COMPANY}:segments:alpha:1",
                   "xbrl_identity": {"concept": "us-gaap:OtherRevenues", "dimensions": {SEG: "fake:AlphaMember"}},
                   "mapping_refs": []}
    control, results = owner_publish([served_nine])
    held = [o for o in step.outcomes_of(results) if o["slot"] == "segments.alpha.2026.Q4"]
    assert held[0]["decision"] == "held" and held[0]["reason"] == "input_changed"
    (request,) = control.published()
    assert ("alpha", "Q4") not in {(o["kpi_key"], o["fiscal_period"]) for o in request["observations"]}


def test_a_nine_months_without_reproducible_evidence_leaves_the_fourth_quarter_held():
    refresh, plan = owner_plan(True)
    refresh._capture = lambda ref: None                       # no original bytes: partial evidence only
    for key, (row, inputs) in list(plan.derived.items()):
        plan.derived[key] = (row, {name: (reading, evidence and replace(evidence, completeness="partial", verification=None),
                                          part) for name, (reading, evidence, part) in inputs.items()})
    control, results = owner_publish(plan=(refresh, plan))
    q4 = [o for o in step.outcomes_of(results) if o["slot"].endswith("Q4")]
    assert {(o["decision"], o["reason"]) for o in q4} == {("held", "input_evidence_partial")}
    assert {o["fiscal_period"] for o in control.published()[0]["observations"]} == {"FY"}


# --- the automated lane ----------------------------------------------------------------------------------------------

class Lane(AutomatedEvidence):
    """The pipeline's attributes AutomatedEvidence reads: stored values, the run's reports' XBRL and captured bytes."""

    def __init__(self, nine=NINE):
        self._l5_company = (COMPANY, CIK)
        self.values = {}
        for kpi, member, ytd in (("alpha", "AlphaMember", 1900e6), ("beta", "BetaMember", 1100e6)):
            self.values[("segments", kpi, "2026", "Q3")] = {
                "group_key": "segments", "kpi_key": kpi, "fiscal_year": "2026", "fiscal_period": "Q3",
                "period_end": "2026-09-30", "value": 600e6, "method": "xbrl", "validation_status": "verified",
                "locator": {"concept": "us-gaap:Revenues", "member": f"fake:{member}", "ytd": ytd, "ytd_total": 3000e6}}
        self._frame, self._parts = frame(nine), {Q3.accession: captured(Q3, nine)}

    def _xbrl(self, ref):
        return type("X", (), {"facts": type("F", (), {"to_dataframe": lambda _self: self._frame})()})()

    def _capture_report(self, ref):
        pass

    def _owner_captured(self, ref):
        return self._parts.get(ref.accession)


def derived_q4(kpi="alpha", value=500e6) -> dict:
    return {"symbol": "FAKE", "group_key": "segments", "kpi_key": kpi, "fiscal_year": "2026", "fiscal_period": "Q4",
            "period_end": "2026-12-31", "value": value, "unit": "currency", "currency": "USD", "method": "derived",
            "validation_status": "verified", "source_accession": ANNUAL.accession, "filed_at": "2027-02-20",
            "locator": {"derived_as": "year less its first nine months",
                        "derived_from": [{"period": "2026 FY", "method": "xbrl", "accession": ANNUAL.accession},
                                         {"period": "2026 Q3", "method": "xbrl", "accession": Q3.accession}]}}


def year_reading(kpi="alpha", millions=2400) -> step.EvidencedReading:
    from kpi_extractor.xbrl.evidence import confirm_in_document, fact_from_frame_row, xbrl_evidence
    part = captured(ANNUAL, YEAR).parts[""]
    row = frame(YEAR).to_dict("records")[1 if kpi == "alpha" else 2]
    fact = confirm_in_document(fact_from_frame_row(row), part.raw)
    stored = {**derived_q4(kpi), "fiscal_period": "FY", "value": millions * 1e6, "method": "xbrl",
              "locator": {"concept": "us-gaap:Revenues", "member": f"fake:{kpi.title()}Member"}}
    return step.EvidencedReading(stored, (xbrl_evidence(fact, part.source, part.raw),), documents=(part.source.payload(),))


def test_the_automated_lane_reads_the_q3_reports_nine_month_fact_as_the_supporting_input():
    lane = Lane()
    (item,) = lane._l5_nine_months([derived_q4()], [Q3, ANNUAL])
    assert isinstance(item, DerivedReading) and item.path == "fy_less_9m"
    nine = item.inputs["9M"]
    assert nine.role == "supporting" and nine.row["fiscal_period"] == "9M" and nine.row["value"] == 1900e6
    (evidence,) = nine.evidence
    assert evidence.completeness == "reproducible" and evidence.locator.period == {"start": "2026-01-01", "end": "2026-09-30"}
    assert evidence.locator.dimensions == {SEG: "fake:AlphaMember"} and evidence.printed_text == "1,900"
    control = Control()
    results = step.publish_readings(control, [year_reading()], run_id="r", job="j", derived=[item], env=ON,
                                    company_id=COMPANY, log=lambda *_: None)
    (request,) = control.published()
    assert [(o["fiscal_period"], o.get("role")) for o in request["observations"]] == [("FY", None), ("9M", "supporting"),
                                                                                       ("Q4", None)]
    rule = request["observations"][2]["evidence"][0]["locator"]
    assert rule["rule"] == "q4_from_fy_less_9m" and rule["rounding"] == "exact"
    assert [i["event_id"] for i in rule["inputs"]] == ["#1", "#2"]
    assert {o["decision"] for o in step.outcomes_of(results)} == {"published"}


def test_the_automated_lane_holds_what_it_cannot_read_as_one_fact():
    lane = Lane()
    balancing = derived_q4()
    lane.values[("segments", "alpha", "2026", "Q3")]["locator"].pop("ytd")      # a balancing row the other rows leave
    restated = {**derived_q4("beta"), "locator": {**derived_q4("beta")["locator"], "derived_from": [
        {"period": "2026 FY", "accession": ANNUAL.accession}, {"period": "2027 Q3", "accession": "acc-2027Q3"}]}}
    held = lane._l5_nine_months([balancing, restated, {**derived_q4(), "locator": {"derived_as": "FY - H1"}}], [Q3, ANNUAL])
    assert [getattr(item, "hold", None) for item in held[:2]] == [
        "the nine months were worked out from the other rows, not printed as one fact",
        "the nine months are the following year's restated comparative"]
    assert isinstance(held[2], dict)
    assert Lane.__new__(Lane)._l5_nine_months.__func__ and AutomatedEvidence._l5_nine_months(
        type("Off", (), {"_l5_company": None})(), [balancing], [Q3]) == [balancing]          # publication off: unchanged


def test_an_automated_q4_continues_a_recorded_series_as_a_period_rule_derivation():
    """Contract v2 section 8.7: the year continues on its concept and dimensions, the Q4 as a period-rule derivation, and
    the supporting nine months need no continuation (no served series)."""
    lane = Lane()
    (item,) = lane._l5_nine_months([derived_q4()], [Q3, ANNUAL])
    earlier = {"company_id": COMPANY, "group_key": "segments", "kpi_key": "alpha", "fiscal_year": "2026",
               "fiscal_period": "Q3", "basis_ref": f"basis:{COMPANY}:segments:1", "head_type": "PUBLISH",
               "head_event_id": "00000000-0000-4000-8000-0000000003a1", "observation_id": "obs_synthetic_alpha_q3",
               "value": "600000000", "unit": "currency", "currency": "USD", "definition_ref": f"def:{COMPANY}:segments:alpha:1",
               "xbrl_identity": {"concept": "us-gaap:Revenues", "dimensions": {SEG: "fake:AlphaMember"}}, "mapping_refs": []}
    control = Control([earlier])
    results = step.publish_readings(control, [year_reading()], run_id="r", job="j", derived=[item], env=ON,
                                    company_id=COMPANY, log=lambda *_: None)
    decided = {(o["slot"], o["role"]): (o["decision"], o["reason"]) for o in step.outcomes_of(results)}
    assert decided[("segments.alpha.2026.FY", "served")] == ("published", "")
    assert decided[("segments.alpha.2026.Q4", "served")] == ("published", "")
    assert decided[("segments.alpha.2026.9M", "supporting")] == ("published", "calculation_input")
    other = dict(earlier, xbrl_identity={"concept": "us-gaap:Revenues", "dimensions": {SEG: "fake:BetaMember"}})
    held = step.publish_readings(Control([other]), [year_reading()], run_id="r", job="j", env=ON, company_id=COMPANY,
                                 log=lambda *_: None)
    assert [(o["decision"], o["reason"]) for o in step.outcomes_of(held)] == [("held", "continuity_unestablished")]
