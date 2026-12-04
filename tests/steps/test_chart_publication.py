"""ASML's real Q3 2026 results slide (EX-99 picture a2026_10x14xpresentation009.jpg, 6-K 0001628280-26-065813, sha256
818c5a31…, from the shared source cache; skipped when absent) through the chart path to a publication request
(steps/chart_evidence.py, readers/chart_totals.py, steps/publish_derived.py). The region pie's shares are printed labels
reopened in the picture; the slide prints its total beside the pie ("Net system sales 8.4 billion"); the amounts v1
stored are the release statements' 8,373.2 million (financial_statementsxusx.htm) times each share. Both labels cite the
one picture, so section 8.5's common document holds; the slide prints no currency, so the TOTAL (EUR) is held by the
section 8.3 rule, and with it every amount. Company and event IDs are SYNTHETIC."""
import io
from datetime import date
from pathlib import Path

import pytest

from kpi_extractor.domain.derivation import exact
from kpi_extractor.sources.base import FilingRef
from kpi_extractor.steps import publish as step
from kpi_extractor.evals.local_paths import sources_dir
from kpi_extractor.steps.chart_evidence import ChartEvidence
from kpi_extractor.steps.publish_derived import DerivedReading
from tests.steps.test_publish_step import Control

SLIDE = sources_dir() / "937966" / "0001628280-26-065813" / "a2026_10x14xpresentation009.jpg"
LINK = "https://www.sec.gov/Archives/edgar/data/937966/000162828026065813/a2026_10x14xpresentation009.jpg"
REF = FilingRef("0001628280-26-065813", "6-K", date(2026, 10, 15), "earnings_release", LINK, period_end=date(2026, 9, 28))
TOTAL = 8373.2e6        # the release statements' Q3 2026 net system sales, € millions


@pytest.fixture(scope="module")
def pie_and_words():
    if not SLIDE.exists():
        pytest.skip("the ASML slide is not in the local source cache")
    from kpi_extractor.readers.charts import ocr_words, read_breakdowns
    image = SLIDE.read_bytes()
    words = ocr_words(image)
    (pie,) = [p for p in read_breakdowns(words) if p.axis == "region" and p.fiscal_period == "Q3"]
    return image, words, pie


def rows_of(pie) -> list[dict]:
    """The v1 rows steps/chart_slides.py `_chart_records` stores: each share of the quarter's amount."""
    total = sum(pie.shares.values())
    return [{"symbol": "ASML", "group_key": "ai_net_system_sales_by_region", "kpi_key": name.lower().replace(" ", ""),
             "kpi_label": name, "fiscal_year": "2026", "fiscal_period": "Q3", "period_end": "2026-09-28", "unit": "currency",
             "currency": "EUR", "value": round(TOTAL * share / total, 2), "method": "chart", "validation_status": "verified",
             "source_accession": REF.accession, "filed_at": "2026-10-15",
             "locator": {"image": LINK, "share": share, "total": TOTAL}} for name, share in pie.shares.items()]


class Lane(ChartEvidence):
    _l5_company = ("co_synthetic_asml", "937966")


def test_the_slides_labels_reach_the_request_path_and_the_unmarked_total_is_held(pie_and_words):
    image, words, pie = pie_and_words
    assert pie.exact and pie.shares["China"] == 23.0
    lane = Lane()
    rows = rows_of(pie)
    lane._l5_keep_chart(pie, rows, image, words, LINK, REF)
    derived = lane._l5_chart_derived()
    assert all(isinstance(item, DerivedReading) for item in derived) and len(derived) == 5
    china = next(item for item in derived if item.row["kpi_label"] == "China")
    share, total = china.inputs["SHARE"], china.inputs["TOTAL"]
    assert share.evidence[0].completeness == total.evidence[0].completeness == "reproducible"
    assert share.evidence[0].payload()["locator"]["value_source"] == "printed_label"
    assert share.evidence[0].printed_text == "23%" and total.evidence[0].printed_text == "8.4"
    assert total.evidence[0].scale_text == "billion" and total.evidence[0].unit_text is None
    assert share.evidence[0].document_ref == total.evidence[0].document_ref          # one picture: section 8.5 holds
    assert exact(china.row["value"]) == exact(TOTAL) * 23 / 100
    control = Control()
    results = step.publish_readings(control, [], run_id="r", job="j", derived=derived, company_id="co_synthetic_asml",
                                    env={"L5_PUBLISH_ENABLED": "true"}, log=lambda *_: None)
    assert control.published() == []
    outcomes = step.outcomes_of(results)
    reasons = {o["slot"].split(".")[1]: o["reason"] for o in outcomes}
    # The picture's lettering loses its spaces ("SouthKorea", "RestofAsia"); labels compare ignoring case and whitespace
    # (section 8.5), so every share names its line, and every amount is held for the total's missing currency.
    assert reasons == {"china": "currency_or_measure", "taiwan": "currency_or_measure", "usa": "currency_or_measure",
                       "southkorea": "currency_or_measure", "restofasia": "currency_or_measure"}
    china_outcome = next(o for o in outcomes if o["slot"].split(".")[1] == "china")
    assert "TOTAL: evidence page prints 8.4 which does not establish EUR" in china_outcome["detail"]


def test_figures_of_one_slide_that_are_not_one_breakdown_are_never_combined(pie_and_words):
    """Section 8.5: the same document is not enough. Another group's total printed on the same slide, or a share label
    naming another line, holds the amount (inputs_unrelated) before any arithmetic."""
    from dataclasses import replace
    image, words, pie = pie_and_words
    lane = Lane()
    lane._l5_keep_chart(pie, rows_of(pie), image, words, LINK, REF)
    china = next(item for item in lane._l5_chart_derived() if item.row["kpi_label"] == "China")
    total, share = china.inputs["TOTAL"], china.inputs["SHARE"]
    other_group = replace(china, inputs={**china.inputs, "TOTAL": replace(total, row={**total.row,
                                                                                      "group_key": "ai_net_sales_total"})})
    other_line = replace(china, row={**china.row, "kpi_label": "Taiwan", "kpi_key": "taiwan"})
    percent_total = replace(china, inputs={**china.inputs, "TOTAL": replace(total, row={**total.row, "unit": "percent"})})
    for item, why in ((other_group, "is of group ai_net_sales_total"), (other_line, "names China, not the derived line"),
                      (percent_total, "TOTAL is a percent")):
        results = step.publish_readings(Control(), [], run_id="r", job="j", derived=[item], company_id="co_synthetic_asml",
                                        env={"L5_PUBLISH_ENABLED": "true"}, log=lambda *_: None)
        (outcome,) = step.outcomes_of(results)
        assert (outcome["decision"], outcome["reason"]) == ("held", "inputs_unrelated") and why in outcome["detail"]


def test_a_pie_whose_shares_do_not_add_up_or_a_slide_with_no_total_is_held(pie_and_words):
    image, words, pie = pie_and_words
    lane = Lane()
    without_total = [w for w in words if "billion" not in w.text]
    lane._l5_keep_chart(pie, rows_of(pie), image, without_total, LINK, REF)
    holds = {item.hold for item in lane._l5_chart_derived()}
    assert holds == {"the slide prints no total beside this pie: the amount's total is in another document (section 8.5)"}


def test_with_a_printed_currency_the_amount_is_a_share_of_total_derivation_of_two_supporting_labels(pie_and_words):
    """SYNTHETIC unit: as if the slide printed "€" beside its total (it does not), to show the request the path builds."""
    from dataclasses import replace
    image, words, pie = pie_and_words
    lane = Lane()
    lane._l5_keep_chart(pie, rows_of(pie), image, words, LINK, REF)
    china = next(item for item in lane._l5_chart_derived() if item.row["kpi_label"] == "China")
    total = china.inputs["TOTAL"]
    china = replace(china, inputs={**china.inputs, "TOTAL": replace(total, evidence=(replace(total.evidence[0], unit_text="€"),))})
    control = Control()
    results = step.publish_readings(control, [], run_id="r", job="j", derived=[china], company_id="co_synthetic_asml",
                                    env={"L5_PUBLISH_ENABLED": "true"}, log=lambda *_: None)
    (request,) = control.published()
    obs = {o["kpi_key"]: o for o in request["observations"]}
    assert (obs["china_share"]["role"], obs["china_share"]["unit"], obs["china_share"]["value"]) == ("supporting", "percent", "23")
    assert (obs["total"]["role"], obs["total"]["value"]) == ("supporting", "8373200000")
    rule = obs["china"]["evidence"][0]["locator"]
    assert rule["rule"] == "share_of_total" and [i["name"] for i in rule["inputs"]] == ["SHARE", "TOTAL"]
    assert obs["china"]["value"] == "1925836000" and len(request["source_documents"]) == 1
    assert [e["reason_code"] for e in request["events"]] == ["calculation_input", "calculation_input", "first_disclosure"]
    assert {o["decision"] for o in step.outcomes_of(results)} == {"published"}


E2E = Path(__file__).resolve().parents[1] / "fixtures" / "l5_e2e" / "chart_asml_q3_2026.json"


def test_the_real_chart_labels_cross_into_the_backend_e2e_fixture(pie_and_words, monkeypatch):
    """The cross-repository chart case (backend supabase/tests/contracts/e2e-v2/chart_asml_q3_2026.json, a copy of
    tests/fixtures/l5_e2e/ written here): the slide's printed share labels, read by the real chart path, as supporting
    observations (calculation inputs, never served) in a request the backend replays; and the slide's printed total,
    which prints no currency, as `held_total` for the backend to refuse on its own (section 8.3). Company: the backend
    tests' fixture company; regenerate with UPDATE_L5_E2E=1."""
    import json
    import os

    from kpi_extractor.ops.publication import Observation, PublicationRequest
    from kpi_extractor.sources import documents as docs
    monkeypatch.setenv("GITHUB_SHA", "00000000e2e0")
    getattr(docs.reader_version, "cache_clear", lambda: None)()
    image, words, pie = pie_and_words
    lane = Lane()
    lane._l5_company = ("co_fixture", "937966")
    lane._l5_keep_chart(pie, rows_of(pie), image, words, LINK, REF)
    derived = lane._l5_chart_derived()
    request = PublicationRequest(run_id="3f7c0a2e-9b1d-4c5e-8a6f-1234567890ab", job="extract:FIXT", filing=REF.accession)
    for item in sorted(derived, key=lambda d: d.row["kpi_key"]):
        share = item.inputs["SHARE"]
        for document in share.documents:
            request.register(document)
        ref = request.observe(Observation.from_row(share.row, company_id="co_fixture",
                                                   definition_ref=f"def:co_fixture:{share.row['group_key']}:{share.row['kpi_key']}:1",
                                                   basis_ref=f"basis:co_fixture:{share.row['group_key']}:1",
                                                   evidence=share.evidence, role="supporting"))
        request.publish(ref, reason_code="calculation_input")
    built = request.build()
    total = derived[0].inputs["TOTAL"]
    text = json.dumps({"description": "ASML Q3 2026 results slide (6-K 0001628280-26-065813, picture "
                                      "a2026_10x14xpresentation009.jpg): the region pie's printed share labels as supporting "
                                      "observations, and the slide's total (printed without a currency) as held_total; built by "
                                      "the extractor's chart path (tests/steps/test_chart_publication.py)",
                       "company_id": "co_fixture", "run_id": "3f7c0a2e-9b1d-4c5e-8a6f-1234567890ab", "request": built,
                       "held_total": {"row": {k: total.row[k] for k in ("group_key", "kpi_key", "fiscal_year", "fiscal_period",
                                                                        "period_end", "value", "unit", "currency")},
                                      "evidence": total.evidence[0].payload()}},
                      indent=2, sort_keys=True, default=str) + "\n"
    assert len(built["observations"]) == 5 and all(o["role"] == "supporting" and o["unit"] == "percent"
                                                   for o in built["observations"])
    if os.environ.get("UPDATE_L5_E2E"):
        E2E.write_text(text)
    assert E2E.read_text() == text
