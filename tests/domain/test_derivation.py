"""One home for derived figures (kpi_extractor/domain/derivation.py, D-7): the typed rules, their refusals, and the
derivation evidence that names exact inputs (G-BAM, acceptance P2-10).

The Brookfield figures are G-BAM's: FY2025 Canada revenue USD 779M less Q1 184M, Q2 196M and Q3 204M is Q4 195M. Every
observation and event ID below is SYNTHETIC (made up for the test, never a production ID)."""
import json
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal
from pathlib import Path

import pytest

from kpi_extractor.domain import derivation as d
from kpi_extractor.evidence import evidence_problem

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "evidence_v2"
BASIS = "basis:co_57hbr97y14:geo:synthetic"
SYNTHETIC = {  # name -> (synthetic observation ID, synthetic serving event ID, availability)
    "FY": ("obs_synthetic_fy2025", "#1", "2026-03-02"),
    "Q1": ("obs_synthetic_q1_2025", "00000000-0000-4000-8000-000000000001", "2025-05-12"),
    "Q2": ("obs_synthetic_q2_2025", "00000000-0000-4000-8000-000000000002", "2025-08-08"),
    "Q3": ("obs_synthetic_q3_2025", "00000000-0000-4000-8000-000000000003", "2025-11-07"),
}


def brookfield(name: str, millions: int, **change) -> d.DerivationValue:
    observation, event, available = SYNTHETIC[name]
    value = d.DerivationValue(Decimal(millions) * 1_000_000, "currency", "USD", BASIS, "2025", name, observation, event,
                              available, "date", "source", "America/New_York", "revenue_by_geography.canada")
    return replace(value, **change)


def q4(**inputs) -> d.DerivationResult:
    named = {"fy": brookfield("FY", 779), "q1": brookfield("Q1", 184), "q2": brookfield("Q2", 196),
             "q3": brookfield("Q3", 204), **inputs}
    return d.q4_from_fy_less_q1_q3(**named)


def test_brookfield_q4_is_the_year_less_its_three_quarters():
    result = q4()
    assert result.value == Decimal(195_000_000) and result.fiscal_period == "Q4" and result.fiscal_year == "2025"
    assert (result.rule, result.formula, result.rounding) == ("q4_from_fy_less_q1_q3", "FY - Q1 - Q2 - Q3", "exact")
    locator = result.locator().payload()
    assert [(i["name"], i["value"], i["event_id"]) for i in locator["inputs"]] == [
        ("FY", "779000000", "#1"), ("Q1", "184000000", SYNTHETIC["Q1"][1]), ("Q2", "196000000", SYNTHETIC["Q2"][1]),
        ("Q3", "204000000", SYNTHETIC["Q3"][1])]
    assert (locator["unit"], locator["currency"], locator["basis_ref"]) == ("currency", "USD", BASIS)


def test_availability_is_the_latest_inputs():
    # TM-4: Q4 is public on 2026-03-02, when the year is, not on any quarter's date.
    assert q4().available_at == "2026-03-02"
    later = q4(q3=brookfield("Q3", 204, available_at="2026-04-01"))
    assert later.available_at == "2026-04-01" and later.locator().available_at == "2026-04-01"
    assert q4(q1=brookfield("Q1", 184, available_at=None)).available_at is None


def test_derivation_evidence_is_reproducible_and_passes_the_contract():
    evidence = d.derivation_evidence(q4(), reader_version="test", config={"rules": "v1"})
    payload = evidence.payload()
    assert evidence_problem(payload) is None
    assert payload["kind"] == "derivation" and payload["reader"] == "derivation" and payload["completeness"] == "reproducible"
    assert payload["source_published_at"] == "2026-03-02" and payload["source_published_precision"] == "date"
    assert payload["reader_config"].startswith("sha256:") and "printed_text" not in payload


def test_the_shared_fixtures_derivation_is_built_field_for_field():
    fixture = json.loads((FIXTURES / "valid_derivation.json").read_text())["evidence"]
    named = {item["name"]: item for item in fixture["locator"]["inputs"]}

    def value(name):
        item = named[name]
        return d.DerivationValue(Decimal(item["value"]), item["unit"], item["currency"], item["basis_ref"], "2025", name,
                                 item["observation_id"], item["event_id"], item["available_at"], "date", "source")
    result = replace(d.q4_from_fy_less_q1_q3(fy=value("FY"), q1=value("Q1"), q2=value("Q2"), q3=value("Q3")),
                     calc_version=fixture["locator"]["calc_version"])
    evidence = d.derivation_evidence(result, reader_version="fixture", config=fixture["reader_config"])
    assert evidence.payload() == fixture


def test_a_revised_input_gives_a_new_derivation_and_leaves_the_earlier_one_untouched():
    first = q4()
    before = d.derivation_evidence(first, reader_version="test", config={}).payload()
    # Q2 read again as 197M: a new observation, served by another event (both synthetic).
    revised = q4(q2=brookfield("Q2", 197, observation_id="obs_synthetic_q2_2025_revised", event_id="#2"))
    after = d.derivation_evidence(revised, reader_version="test", config={}).payload()
    assert revised.value == Decimal(194_000_000) and first.value == Decimal(195_000_000)
    assert before == d.derivation_evidence(first, reader_version="test", config={}).payload()
    assert after["locator"]["inputs"][2]["observation_id"] == "obs_synthetic_q2_2025_revised" != before["locator"]["inputs"][2]["observation_id"]
    with pytest.raises(FrozenInstanceError):
        first.value = Decimal(1)  # type: ignore[misc]


@pytest.mark.parametrize("change, why", [
    ({"unit": "count"}, "in count"),
    ({"currency": "CAD"}, "in CAD"),
    ({"basis_ref": "basis:other"}, "on basis"),
    ({"fiscal_year": "2024"}, "fiscal years"),
    ({"fiscal_period": "Q4"}, "not Q3"),
])
def test_incompatible_inputs_are_refused(change, why):
    with pytest.raises(d.DerivationRefused, match=why):
        q4(q3=brookfield("Q3", 204, **change))


def test_shares_and_ratios_are_never_summed():
    percent = {name: brookfield(name, 10, unit="percent", currency=None) for name in ("FY", "Q1", "Q2", "Q3")}
    with pytest.raises(d.DerivationRefused, match="does not add up"):
        d.q4_from_fy_less_q1_q3(fy=percent["FY"], q1=percent["Q1"], q2=percent["Q2"], q3=percent["Q3"])


def test_label_only_inputs_give_no_native_evidence_and_no_invented_id():
    label_only = q4(q1=brookfield("Q1", 184, observation_id=None, event_id=None))
    assert label_only.value == Decimal(195_000_000)  # the arithmetic still holds
    assert "Q1 lacks observation_id, event_id" in label_only.lineage_problem
    with pytest.raises(d.IncompleteLineage, match="Q1 lacks"):
        label_only.locator()
    with pytest.raises(d.IncompleteLineage):
        d.derivation_evidence(label_only, reader_version="test", config={})


def test_a_malformed_event_reference_is_refused_by_the_contract_check():
    with pytest.raises(d.IncompleteLineage, match="event_id"):
        d.derivation_evidence(q4(q1=brookfield("Q1", 184, event_id="event-one")), reader_version="t", config={})


def test_the_other_rules():
    fy, h1 = brookfield("FY", 779), brookfield("Q1", 380, fiscal_period="H1")
    half = d.h2_from_fy_less_h1(fy=fy, h1=h1, rounding=2)
    assert half.value == Decimal("399000000.00") and half.fiscal_period == "H2" and half.rounding == "2"
    assert half.locator().payload()["rounding"] == "2"
    nine = d.q4_from_fy_less_9m(fy=fy, nine_months=brookfield("Q3", 584, fiscal_period="9M"))
    assert nine.value == Decimal(195_000_000) and nine.formula == "FY - 9M"
    year = d.fy_from_quarters(q1=brookfield("Q1", 184), q2=brookfield("Q2", 196), q3=brookfield("Q3", 204),
                              q4=brookfield("Q3", 195, fiscal_period="Q4"))
    assert year.value == Decimal(779_000_000) and year.fiscal_period == "FY"
    share = brookfield("Q3", 0, value=Decimal(25), unit="percent", currency=None, line="revenue_by_geography.canada_share")
    whole = brookfield("Q3", 816, line="revenue_by_geography.total")
    amount = d.share_of_total(share_=share, total_=whole)
    assert amount.value == Decimal(204_000_000) and amount.unit == "currency" and amount.currency == "USD"
    assert amount.formula == "TOTAL * SHARE / 100" and [n for n, _ in amount.inputs] == ["SHARE", "TOTAL"]
    assert d.share_of_total(share_=replace(share, value=Decimal("57.3")), total_=whole, rounding=0).value == Decimal(467_568_000)
    with pytest.raises(d.DerivationRefused, match="not percent"):
        d.share_of_total(share_=brookfield("Q3", 25), total_=whole)
    with pytest.raises(d.DerivationRefused, match="not an amount"):
        d.share_of_total(share_=share, total_=replace(whole, unit="ratio"))
    part = brookfield("Q3", 204, line="revenue_by_geography.canada")
    rest = d.remainder(total_=whole, rows=[part, brookfield("Q3", 500)])
    assert rest.value == Decimal(112_000_000) and rest.formula == "TOTAL - ROW1 - ROW2"


def test_rules_refuse_mixed_periods_for_shares_and_remainders():
    with pytest.raises(d.DerivationRefused, match="one period"):
        d.share_of_total(share_=brookfield("Q3", 0, value=Decimal(25), unit="percent", currency=None), total_=brookfield("Q2", 800))
    with pytest.raises(d.DerivationRefused, match="one period"):
        d.remainder(total_=brookfield("Q3", 800), rows=[brookfield("Q2", 100)])
    with pytest.raises(d.DerivationRefused, match="needs the rows"):
        d.remainder(total_=brookfield("Q3", 800), rows=[])


def test_the_arithmetic_is_the_one_both_paths_always_did():
    # Floats (stored v1 rows) come out bit for bit as the expressions the paths used before the move.
    for whole, parts in [(779.1, [184.3, 196.7, 204.05]), (0.3, [0.1, 0.2]), (1e15 + 0.5, [3.3])]:
        assert d.less(whole, parts) == whole - sum(parts)
        assert d.total(parts) == sum(parts)
        assert d.rounded(d.less(whole, parts), 2) == round(whole - sum(parts), 2)
    assert d.less(779.0, [584.0]) == 779.0 - 584.0
    assert d.rounded(Decimal("0.125"), 2) == Decimal("0.12")  # a Decimal rounds half to even


def test_exact_values_and_text():
    assert d.exact(195000000.0) == Decimal("195000000.0") and d.exact_text(d.exact(195000000.0)) == "195000000"
    assert d.exact_text(Decimal("7.79E+8")) == "779000000" and d.exact_text(Decimal("0.50")) == "0.5"
    assert d.DerivationValue.from_row({"value": 184e6, "unit": "currency", "currency": "USD", "fiscal_year": 2025,
                                       "fiscal_period": "Q1", "group_key": "g", "kpi_key": "k"}, basis_ref=BASIS).line == "g.k"
