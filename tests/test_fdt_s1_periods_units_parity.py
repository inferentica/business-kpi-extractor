"""FDT-S1 Cross-Language Parity & Consumer Regression Suite (`periods_v1` & `units_v1`).

Runs 100% of `tests/fixtures/periods_v1/cases.json`, `tests/fixtures/units_v1/units_manifest.json`, and
`tests/fixtures/units_v1/cases.json`, plus regression tests for every FDT-S1 Python consumer module.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from kpi_extractor.discovery import supplemental_grid as sg
from kpi_extractor.domain import derivation as drv
from kpi_extractor.domain.derive import _combine_year_to_date, _is_summable_value, derive_periods
from kpi_extractor.domain.fiscal import (
    fiscal_label,
    fiscal_year_next,
    is_transition_fiscal_year,
    learn_year_offset,
)
from kpi_extractor.domain.periods import (
    CalendarRegime,
    FinancialPeriod,
    LegacyPeriodAttachment,
    calendar_regime_id_of,
    derivation_period_problem,
    duration_comparability,
    financial_period_id_of,
    inclusive_days,
    is_period_equivalent,
    parse_fiscal_year_parts,
    period_containment,
    period_overlap_state,
    period_sort_key,
    regime_compatibility,
    window_applies_to_period,
)
from kpi_extractor.domain.units import (
    CANONICAL_UNITS,
    CONVERSION_AUTHORITIES,
    INCOMPATIBLE_DIMENSION_PAIRS,
    ISO_4217_CODES,
    MANIFEST_VERSION,
    SCHEMA_VERSION,
    UNIT_CATEGORIES,
    UNIT_STATUSES,
    XBRL_UTR_MAP,
    UnitDescriptor,
    is_iso_4217_code,
    is_temporal_summable,
    unit_arithmetic_problem,
    unit_descriptor_problem,
)
from kpi_extractor.evidence import Evidence, TableLocator, Verification, evidence_problem
from kpi_extractor.evidence.printed import printed_currencies, printed_number, printed_scale, printed_value_problem
from kpi_extractor.identity.contracts import FiscalWindow, fiscal_window_for
from kpi_extractor.identity.temporal import temporal_problem
from kpi_extractor.mappings.record import PERIOD_SEMANTICS, MappingRecord
from kpi_extractor.mappings.replay import _DURATION
from kpi_extractor.mappings.reuse import read_later
from kpi_extractor.ops import publication as pub
from kpi_extractor.ops.slots import SlotBook, period_fits
from kpi_extractor.owner.periods import Period
from kpi_extractor.owner.resolve import Fact, resolve_xbrl
from kpi_extractor.owner.sources import XbrlSource
from kpi_extractor.registry.view import RegistryView, covers, period_rank

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PERIODS_CASES = json.loads((FIXTURES / "periods_v1" / "cases.json").read_text())
UNITS_MANIFEST = json.loads((FIXTURES / "units_v1" / "units_manifest.json").read_text())
UNITS_CASES = json.loads((FIXTURES / "units_v1" / "cases.json").read_text())
PERIODS = PERIODS_CASES["periods"]


def _resolve_period(ref_or_dict):
    if ref_or_dict is None:
        return None
    if isinstance(ref_or_dict, str):
        return PERIODS[ref_or_dict]
    return ref_or_dict


# --- 1. periods_v1 shared fixture parity -----------------------------------------------------------------------------

def test_sha256_identity_digests_match_s0_c2_specification():
    cal_id = calendar_regime_id_of("co_fdx", "may31_month_end")
    expected_cal = "cal_" + hashlib.sha256(b"co_fdx|may31_month_end").hexdigest()[:32]
    assert cal_id == expected_cal

    native = FinancialPeriod.from_dict(PERIODS["fdx_2026t_fy"])
    expected_native = "fp_" + hashlib.sha256(
        b"co_fdx|transition|duration|2025-06-01|2025-12-31|cal_22222222222222222222222222222222"
    ).hexdigest()[:32]
    assert financial_period_id_of(native) == expected_native

    instant = FinancialPeriod.from_dict(PERIODS["std_2025_q4_instant"])
    expected_instant = "fp_" + hashlib.sha256(
        b"co_std|regular|instant||2025-12-31|cal_11111111111111111111111111111111"
    ).hexdigest()[:32]
    assert financial_period_id_of(instant) == expected_instant

    legacy = FinancialPeriod.from_dict(PERIODS["legacy_2026t_undated"])
    expected_legacy = "fp_leg_" + hashlib.sha256(b"co_fdx|2026T|FY||legacy_unknown").hexdigest()[:32]
    assert financial_period_id_of(legacy) == expected_legacy


@pytest.mark.parametrize("case", PERIODS_CASES["calendar_regime_id_cases"], ids=lambda c: c["id"])
def test_periods_v1_calendar_regime_id_cases(case):
    a_id = calendar_regime_id_of(case["a"]["company_id"], case["a"]["regime_key"])
    b_id = calendar_regime_id_of(case["b"]["company_id"], case["b"]["regime_key"])
    assert (a_id == b_id) is case["expect_same_id"]


@pytest.mark.parametrize("case", PERIODS_CASES["identity_cases"], ids=lambda c: c["id"])
def test_periods_v1_identity_cases(case):
    a = PERIODS[case["a_ref"]] if "a_ref" in case else case["a"]
    b = PERIODS[case["b_ref"]] if "b_ref" in case else case["b"]
    same = financial_period_id_of(a) == financial_period_id_of(b)
    assert same is case["expect_same_id"]


@pytest.mark.parametrize("case", PERIODS_CASES["sort_order_cases"], ids=lambda c: c["id"])
def test_periods_v1_sort_order_cases(case):
    ka = period_sort_key(PERIODS[case["a"]])
    kb = period_sort_key(PERIODS[case["b"]])
    if case["expect_order"] == "before":
        assert ka < kb, (ka, kb)
    elif case["expect_order"] == "after":
        assert ka > kb, (ka, kb)
    else:
        assert ka == kb, (ka, kb)


@pytest.mark.parametrize("case", PERIODS_CASES["overlap_cases"], ids=lambda c: c["id"])
def test_periods_v1_overlap_cases(case):
    assert period_overlap_state(PERIODS[case["a"]], PERIODS[case["b"]]) == case["expect"]


@pytest.mark.parametrize("case", PERIODS_CASES["containment_cases"], ids=lambda c: c["id"])
def test_periods_v1_containment_cases(case):
    assert period_containment(PERIODS[case["outer"]], PERIODS[case["inner"]]) == case["expect"]


@pytest.mark.parametrize("case", PERIODS_CASES["equivalence_cases"], ids=lambda c: c["id"])
def test_periods_v1_equivalence_cases(case):
    assert is_period_equivalent(PERIODS[case["a"]], PERIODS[case["b"]]) is case["expect"]


@pytest.mark.parametrize("case", PERIODS_CASES["comparability_cases"], ids=lambda c: c["id"])
def test_periods_v1_comparability_cases(case):
    assert duration_comparability(PERIODS[case["a"]], PERIODS[case["b"]], purpose=case["purpose"]) == case["expect"]


@pytest.mark.parametrize("case", PERIODS_CASES["regime_cases"], ids=lambda c: c["id"])
def test_periods_v1_regime_cases(case):
    assert regime_compatibility(PERIODS[case["a"]], PERIODS[case["b"]]) == case["expect"]


@pytest.mark.parametrize("case", PERIODS_CASES["window_cases"], ids=lambda c: c["id"])
def test_periods_v1_window_cases(case):
    got = window_applies_to_period(
        _resolve_period(case["from"]),
        _resolve_period(case["to"]),
        _resolve_period(case["target"]),
        mode=case["mode"],
    )
    assert got is case["expect"]


@pytest.mark.parametrize("case", PERIODS_CASES["derivation_cases"], ids=lambda c: c["id"])
def test_periods_v1_derivation_cases(case):
    inputs = [{"name": item["name"], "period": PERIODS[item["period"]]} for item in case["inputs"]]
    problem = derivation_period_problem(
        case["rule"],
        PERIODS[case["target"]],
        inputs,
        temporal_semantics=case["temporal_semantics"],
        temporal_aggregation_rule=case["temporal_aggregation_rule"],
    )
    if case["expect_valid"]:
        assert problem is None, problem
    else:
        assert problem is not None


def test_period_sort_key_inclusive_days_and_non_truncating_fy_parts():
    assert inclusive_days(date(2025, 1, 1), date(2025, 3, 31)) == 90
    assert inclusive_days(date(2025, 6, 1), date(2025, 12, 31)) == 214
    assert inclusive_days(date(2024, 1, 29), date(2025, 2, 2)) == 371
    assert parse_fiscal_year_parts("2026") == (2026, "")
    assert parse_fiscal_year_parts("2026T") == (2026, "T")
    assert parse_fiscal_year_parts("bad") == (None, "bad")
    assert parse_fiscal_year_parts(None) == (None, "")

    ordered = sorted(
        ["std_2025_fy", "std_2025_q4", "std_2025_h2", "std_2025_q4_instant", "std_2025_q1"],
        key=lambda k: period_sort_key(PERIODS[k]),
    )
    assert ordered == ["std_2025_q1", "std_2025_q4_instant", "std_2025_q4", "std_2025_h2", "std_2025_fy"]


# --- 2. units_v1 shared manifest & fixture parity --------------------------------------------------------------------

def test_units_manifest_exact_parity():
    assert MANIFEST_VERSION == UNITS_MANIFEST["manifest_version"]
    assert SCHEMA_VERSION == UNITS_MANIFEST["schema_version"]
    assert UNIT_CATEGORIES == frozenset(UNITS_MANIFEST["categories"])
    assert UNIT_STATUSES == frozenset(UNITS_MANIFEST["unit_statuses"])
    assert CONVERSION_AUTHORITIES == frozenset(UNITS_MANIFEST["conversion_authorities"])
    assert ISO_4217_CODES == frozenset(UNITS_MANIFEST["iso_4217_codes"])
    assert is_iso_4217_code("PLN") and is_iso_4217_code("USD") and not is_iso_4217_code("ZZZ")
    assert {k: sorted(v) for k, v in CANONICAL_UNITS.items()} == {
        k: sorted(v) for k, v in UNITS_MANIFEST["canonical_units"].items()
    }
    assert {k: {"category": v[0], "unit_code": v[1]} for k, v in XBRL_UTR_MAP.items()} == UNITS_MANIFEST["xbrl_utr_map"]
    assert INCOMPATIBLE_DIMENSION_PAIRS == frozenset(
        frozenset(pair) for pair in UNITS_MANIFEST["incompatible_dimension_pairs"]
    )


@pytest.mark.parametrize("case", UNITS_CASES["descriptor_cases"], ids=lambda c: c["id"])
def test_units_v1_descriptor_cases(case):
    problem = unit_descriptor_problem(case["descriptor"], case["unit"], case["currency"])
    if case["expect_valid"]:
        assert problem is None, problem
        rt = UnitDescriptor.from_dict(case["descriptor"]).to_dict()
        assert unit_descriptor_problem(rt, case["unit"], case["currency"]) is None
    else:
        assert problem is not None
        if expected := case.get("expect_problem_contains"):
            assert expected.lower() in problem.lower(), problem


@pytest.mark.parametrize("case", UNITS_CASES["arithmetic_cases"], ids=lambda c: c["id"])
def test_units_v1_arithmetic_cases(case):
    problem = unit_arithmetic_problem(case["a"], case["b"])
    assert (problem is None) is case["expect_compatible"], problem


@pytest.mark.parametrize("case", UNITS_CASES["printed_value_cases"], ids=lambda c: c["id"])
def test_units_v1_printed_value_cases(case):
    problem = printed_value_problem(
        case["evidence"],
        case["value"],
        case["unit"],
        case["currency"],
        case["filing_currency"],
        unit_descriptor=case["unit_descriptor"],
    )
    assert (problem is None) is case["expect_valid"], problem


def test_is_temporal_summable_matrix():
    assert is_temporal_summable("period_flow", "sum_disjoint_flows")
    assert is_temporal_summable("period_flow", None)
    assert not is_temporal_summable("point_in_time", "latest_snapshot")
    assert not is_temporal_summable("period_average", "day_weighted_average")
    assert not is_temporal_summable("annualized_run_rate", "latest_snapshot")
    assert not is_temporal_summable("period_change", "bridge_reconciled_sum_only")
    assert not is_temporal_summable("period_flow", "recompute_from_components")


# --- 3. S1 consumer regression tests ---------------------------------------------------------------------------------

def test_fiscal_supports_transition_and_stub_without_crashing():
    assert fiscal_label(date(2025, 12, 31), "0531", annual=True, allow_nonstandard=True) == ("2026T", "FY")
    assert fiscal_label(date(2025, 7, 15), "0531", allow_nonstandard=True) == ("2026T", "STUB")
    assert fiscal_label(date(2025, 12, 31), "1231", annual=True, transition=True) == ("2025T", "FY")
    assert is_transition_fiscal_year("2026T") and not is_transition_fiscal_year("2026")
    assert fiscal_year_next("2025") == "2026" and fiscal_year_next("2026T") is None
    # Nonstandard sample ignored without .isdigit() crash
    samples = [(date(2025, 12, 31), "2026T", True), (date(2025, 5, 31), "2025", True)]
    assert learn_year_offset(samples, "0531") == 0


def test_identity_contracts_and_temporal_handle_2026t():
    win = fiscal_window_for("2026T-FY")
    assert win is not None and win.fiscal_year == "2026T" and win.fiscal_period == "FY"
    win2 = fiscal_window_for({
        "fiscal_year": "2026T",
        "fiscal_period": "FY",
        "start_date": "2025-06-01",
        "end_date": "2025-12-31",
    })
    assert isinstance(win2, FiscalWindow) and win2.fiscal_year == "2026T"
    assert win2.to_financial_period("co_fdx").period_days == 214
    q = SimpleNamespace(
        temporal=None,
        effective_period=win2,
        period=None,
        fiscal_year_end=None,
        cutoff=None,
    )
    # Must not raise TypeError: unsupported operand type(s) for -: 'str' and 'int'
    assert temporal_problem("In fiscal year 2025, revenue was defined...", "old_definition", q) is not None


def test_registry_view_and_slots_s1_upgrades():
    assert period_rank({"fiscal_year": "2026", "fiscal_period": "FY"}) != period_rank(
        {"fiscal_year": "2026T", "fiscal_period": "FY"}
    )
    assert covers({"fiscal_year": "2025", "fiscal_period": "Q1"}, {"fiscal_year": "2025", "fiscal_period": "Q3"},
                  {"fiscal_year": "2025", "fiscal_period": "9M"})
    assert not covers({"fiscal_year": "2025", "fiscal_period": "Q2"}, None,
                      {"fiscal_year": "2025", "fiscal_period": "H1"})
    # Inclusive day boundary: 2025-01-01..2025-03-21 is 80 inclusive days (79 exclusive)
    assert period_fits({"start": "2025-01-01", "end": "2025-03-21"},
                       {"fiscal_period": "Q1", "period_end": "2025-03-21"})
    assert not period_fits({"start": "2025-01-01", "end": "2025-03-20"},
                           {"fiscal_period": "Q1", "period_end": "2025-03-20"})
    fp_pred = financial_period_id_of(PERIODS["pred_2026_q2"])
    fp_succ = financial_period_id_of(PERIODS["succ_2026_q2"])
    desc = UNITS_CASES["descriptor_cases"][0]["descriptor"]
    book = SlotBook({
        "slots": [
            {
                "company_id": "co_reorg", "group_key": "seg", "kpi_key": "rev",
                "fiscal_year": "2026", "fiscal_period": "Q2", "basis_ref": "basis:co_reorg:seg:1",
                "definition_ref": "def:co_reorg:seg:rev:1", "value": "100", "unit": "currency", "currency": "USD",
                "head_event_id": "e1", "head_type": "PUBLISH", "observation_id": "obs1",
                "financial_period_id": fp_pred, "slot_period_key": fp_pred, "unit_descriptor": desc,
            },
            {
                "company_id": "co_reorg", "group_key": "seg", "kpi_key": "rev",
                "fiscal_year": "2026", "fiscal_period": "Q2", "basis_ref": "basis:co_reorg:seg:1",
                "definition_ref": "def:co_reorg:seg:rev:1", "value": "200", "unit": "currency", "currency": "USD",
                "head_event_id": "e2", "head_type": "PUBLISH", "observation_id": "obs2",
                "financial_period_id": fp_succ, "slot_period_key": fp_succ, "unit_descriptor": desc,
            },
        ]
    })
    h_pred = book.head("co_reorg", {"group_key": "seg", "kpi_key": "rev", "fiscal_year": "2026", "fiscal_period": "Q2",
                                    "financial_period_id": fp_pred}, "basis:co_reorg:seg:1")
    h_succ = book.head("co_reorg", {"group_key": "seg", "kpi_key": "rev", "fiscal_year": "2026", "fiscal_period": "Q2",
                                    "financial_period_id": fp_succ}, "basis:co_reorg:seg:1")
    assert h_pred["value"] == "100" and h_succ["value"] == "200"
    assert h_pred["unit_descriptor"] == desc and h_succ["slot_period_key"] == fp_succ


def test_derivation_and_derive_enforce_s0_c4_and_2026t_safety():
    mw = UNITS_CASES["descriptor_cases"][13]["descriptor"]
    mwh = UNITS_CASES["descriptor_cases"][14]["descriptor"]
    # Snapshot refused on Q4 = FY - 9M
    snap_fy = drv.DerivationValue(Decimal(500), "currency", "USD", "b1", "2025", "FY",
                                  temporal_semantics="point_in_time", temporal_aggregation_rule="latest_snapshot",
                                  financial_period=FinancialPeriod.from_dict(PERIODS["std_2025_fy"]))
    snap_9m = drv.DerivationValue(Decimal(400), "currency", "USD", "b1", "2025", "9M",
                                  temporal_semantics="point_in_time", temporal_aggregation_rule="latest_snapshot",
                                  financial_period=FinancialPeriod.from_dict(PERIODS["std_2025_9m"]))
    with pytest.raises(drv.DerivationRefused, match="not temporally summable"):
        drv.q4_from_fy_less_9m(fy=snap_fy, nine_months=snap_9m, target_period=PERIODS["std_2025_q4"])

    # Average refused on fy_from_quarters
    avg_qs = [drv.DerivationValue(Decimal(100), "currency", "USD", "b1", "2025", q,
                                  temporal_semantics="period_average", temporal_aggregation_rule="day_weighted_average")
              for q in ("Q1", "Q2", "Q3", "Q4")]
    with pytest.raises(drv.DerivationRefused, match="not temporally summable"):
        drv.fy_from_quarters(q1=avg_qs[0], q2=avg_qs[1], q3=avg_qs[2], q4=avg_qs[3])

    # Unit incompatibility (MW vs MWh) refused
    a = drv.DerivationValue(Decimal(100), "MW", None, "b1", "2025", "FY", unit_descriptor=mw)
    b = drv.DerivationValue(Decimal(60), "MW", None, "b1", "2025", "9M", unit_descriptor=mwh)
    with pytest.raises(drv.DerivationRefused, match="incompatible"):
        drv.q4_from_fy_less_9m(fy=a, nine_months=b)

    # Direct reported Q4 priority respected
    fy_flow = drv.DerivationValue(Decimal(1000), "currency", "USD", "b1", "2025", "FY")
    m9_flow = drv.DerivationValue(Decimal(700), "currency", "USD", "b1", "2025", "9M")
    q4_direct = drv.DerivationValue(Decimal(300), "currency", "USD", "b1", "2025", "Q4")
    with pytest.raises(drv.DerivationRefused, match="direct issuer-reported"):
        drv.q4_from_fy_less_9m(fy=fy_flow, nine_months=m9_flow, direct_reported=q4_direct)

    # derive_periods does not crash on "2026T"
    rows_2026t = [
        {"group_key": "seg", "group_kind": "revenue_breakdown", "kpi_key": "a", "fiscal_year": "2026T",
         "fiscal_period": "FY", "period_end": "2025-12-31", "value": 100, "method": "xbrl",
         "validation_status": "verified", "notes": [], "locator": {"total": 100}},
        {"group_key": "seg", "group_kind": "revenue_breakdown", "kpi_key": "a", "fiscal_year": "2026T",
         "fiscal_period": "Q1", "period_end": "2025-08-31", "value": 40, "method": "xbrl",
         "validation_status": "verified", "notes": [], "locator": {"total": 40}},
    ]
    assert derive_periods(rows_2026t) == []


def test_owner_periods_and_resolve_s1_safety():
    p_trans = Period("2026T", "Q4", date(2025, 12, 31))
    with pytest.raises(ValueError, match="nonstandard fiscal year"):
        p_trans.following(date(2026, 3, 31))
    # Owner resolve_xbrl uses inclusive days and supports transition_stub duration
    stub_fact = Fact("Revenues", date(2025, 11, 17), date(2025, 12, 31), frozenset(), 55.0)
    src = XbrlSource(concepts=["Revenues"], members={})
    found = resolve_xbrl([stub_fact], src, date(2025, 12, 31), "transition_stub")
    assert found.status == "one" and found.value == 55.0


def test_printed_disambiguation_and_compound_xbrl():
    assert printed_number("$3.45/gal").number == Decimal("3.45")
    assert printed_number("$25.50/car").number == Decimal("25.50")
    assert printed_number("125 bps").number == Decimal("125")
    assert printed_number("420 MW").number == Decimal("420")
    assert printed_number("1,250 MWh").number == Decimal("1250")
    assert printed_number("PLN 250").number == Decimal("250")
    assert printed_currencies({"kind": "xbrl", "locator": {"unit": "iso4217:USD/utr:gal"}}) == ({"USD"}, False)
    assert printed_scale({"kind": "table", "unit_text": "MW", "scale_text": None}) == 0
    assert printed_scale({"kind": "table", "unit_text": "MWh", "scale_text": None}) == 0
    assert printed_scale(
        {"kind": "table", "unit_text": "m", "scale_text": None},
        unit_descriptor={"category": "physical_quantity", "unit_code": "m"},
    ) == 0


def test_publication_v3_and_v2_compatibility():
    from kpi_extractor.domain.registered_documents import document_ref_of

    sha = "a" * 64
    doc_ref = document_ref_of("co_fdx", "0000104891-26-000001", "fdx-10kt.htm", sha)
    reg = {
        "document_ref": doc_ref, "company_id": "co_fdx", "cik": "0000104891",
        "accession": "0000104891-26-000001", "document": "fdx-10kt.htm", "document_type": "10-KT",
        "form": "10-KT", "url": "https://www.sec.gov/Archives/edgar/data/104891/000010489126000001/fdx-10kt.htm",
        "content_sha256": sha, "byte_length": 2048, "capture": "fixture",
        "disclosed_at": "2026-02-20T21:00:00Z", "disclosed_precision": "second", "disclosed_basis": "edgar_acceptance",
    }
    ev = Evidence(
        locator=TableLocator(table="t1", table_index=0, heading="Rev", section=("Segments",), row_label="Express",
                             row_index=1, column_header=("2026T",), column_index=1, cell_text="$420"),
        printed_text="$420", reader="table", reader_version="1.0", reader_config="sha256:" + "c" * 64,
        source_published_at="2026-02-20T21:00:00Z", source_published_precision="second",
        source_published_confidence="source", completeness="reproducible", disclosure_role="direct",
        document_ref=doc_ref, accession=reg["accession"], document=reg["document"], document_sha256=sha,
        unit_text="USD", scale_text="in millions",
        verification=Verification(reopened_text="$420", reader_version="1.0"),
    )
    assert evidence_problem(ev.payload()) is None

    regime = CalendarRegime(company_id="co_fdx", regime_key="dec31_month_end", calendar_type="month_end",
                            nominal_fye_mmdd="1231")
    fp = FinancialPeriod.from_dict(PERIODS["fdx_2026t_fy"])
    att = LegacyPeriodAttachment(company_id="co_fdx", fiscal_year="2026T", fiscal_period="FY",
                                 financial_period_id=fp.period_id,
                                 attachment_id="00000000-0000-4000-8000-000000000001")
    desc = UNITS_CASES["descriptor_cases"][0]["descriptor"]

    req = pub.PublicationRequest(run_id="r1", job="j1", filing=reg["accession"],
                                 filing_currencies={reg["accession"]: "USD"})
    req.register(reg)
    req.add_calendar_regime(regime)
    req.add_financial_period(fp)
    req.add_legacy_period_attachment(att)
    obs_ref = req.observe(pub.Observation(
        company_id="co_fdx", group_key="segments", kpi_key="express", fiscal_year="2026T", fiscal_period="FY",
        period_end="2025-12-31", value=Decimal("420000000"), unit="currency", currency="USD",
        definition_ref="def:co_fdx:segments:express:1", basis_ref="basis:co_fdx:segments:1",
        evidence=(ev,), financial_period_id=fp.period_id, unit_descriptor=desc,
        period_classification="transition_period",
    ))
    req.publish(obs_ref)
    built = req.build()
    assert built["contract_version"] == 3
    assert pub.publish_payload(built)["contract_version"] == 3
    assert len(built["calendar_regimes"]) == 1 and len(built["financial_periods"]) == 1
    assert len(built["legacy_period_attachments"]) == 1
    assert built["observations"][0]["financial_period_id"] == fp.period_id
    assert built["observations"][0]["unit_descriptor"] == desc

    # Nonstandard 2026T without financial_period_id refused
    bad_req = pub.PublicationRequest(run_id="r2", job="j1", filing=reg["accession"])
    with pytest.raises(pub.PublicationBuildError, match="financial_period_id"):
        bad_req.observe(pub.Observation(
            company_id="co_fdx", group_key="segments", kpi_key="express", fiscal_year="2026T", fiscal_period="FY",
            period_end="2025-12-31", value=Decimal("420000000"), unit="currency", currency="USD",
            definition_ref="def:co_fdx:segments:express:1", basis_ref="basis:co_fdx:segments:1", evidence=(ev,),
        ))


def test_supplemental_grid_preserves_2026t_suffix():
    assert sg._year("2026T") == "2026T"
    assert sg._year("FY2026T") == "2026T"
    assert sg._year("FY26T") == "2026T"
    assert sg._year("2026") == 2026
    col_q = sg._column_of(1, "Q1 2026T", "")
    assert col_q is not None and col_q.year == "2026T" and col_q.label == "Q1"
    assert col_q.period("1231")[0] == "2026T"
    col_fy = sg._column_of(2, "FY2026T", "")
    assert col_fy is not None and col_fy.year == "2026T" and col_fy.label == "FY"
    assert col_fy.period("1231")[0] == "2026T"


def test_mappings_extended_period_semantics_and_unit_descriptor():
    assert "transition_stub" in PERIOD_SEMANTICS and "custom_duration" in PERIOD_SEMANTICS
    assert "transition_stub" in _DURATION and "custom_duration" in _DURATION
    mw_desc = UNITS_CASES["descriptor_cases"][13]["descriptor"]
    rec = MappingRecord(
        company_id="co_1", metric_key="metk:power", group_key="ops", kpi_key="capacity",
        definition_ref="def:co_1:ops:capacity:1", basis_ref="basis:co_1:ops:1",
        source_kind="xbrl",
        locator={"kind": "xbrl", "concepts": ["PowerCapacity"], "members": {}, "side": "report", "concept": "co:PowerCapacity"},
        filing_types=("10-KT",), period_semantics="transition_stub", unit="MW",
        state="active", unit_descriptor=mw_desc,
    )
    sec = rec.section()
    assert sec["period_semantics"] == "transition_stub" and sec["unit_descriptor"] == mw_desc
    view_item = rec.view_item()
    restored = MappingRecord.from_view(view_item, rec.metric_key, rec.company_id)
    assert restored.unit_descriptor == mw_desc and restored.period_semantics == "transition_stub"

    view = RegistryView(
        company_id="co_1",
        links=[{"group_key": "ops", "kpi_key": "capacity", "metric_id": "met_1",
                "definition_ref": "def:co_1:ops:capacity:1", "basis_ref": "basis:co_1:ops:1",
                "status": "established", "effective_from": None, "effective_to": None}],
        mappings=[{**view_item, "metric_id": "met_1"}],
    )
    stub_fact = Fact("PowerCapacity", date(2025, 11, 17), date(2025, 12, 31), frozenset(), 420.0)
    res = read_later(
        view, {**view_item, "metric_id": "met_1"},
        {"group_key": "ops", "kpi_key": "capacity", "unit": "MW", "currency": None, "metric_key": rec.metric_key},
        fiscal_year="2026T", fiscal_period="STUB1", period_end=date(2025, 12, 31),
        accession="0000000000-26-000001", facts=[stub_fact],
    )
    assert res.status == "read" and res.value == 420.0 and res.row["unit_descriptor"] == mw_desc


# --- 4. S1 Review Fix Regressions (S1-R02, R03, R04, R05, R08, R10) --------------------------------------------------

def test_s1_r02_unit_descriptor_invariants():
    base_usd = dict(UNITS_CASES["descriptor_cases"][0]["descriptor"])
    # obs_unit == "unknown" with non-unknown descriptor refused
    assert unit_descriptor_problem(base_usd, "unknown", None) is not None
    # conversion_authority invariants
    assert unit_descriptor_problem({**base_usd, "conversion_authority": "none", "printed_scale_exp": 6, "normalization_factor": 1}) is not None
    assert unit_descriptor_problem({**base_usd, "conversion_authority": "lossless_decimal_scale", "printed_scale_exp": 6, "normalization_factor": 1000}) is not None
    assert unit_descriptor_problem({**base_usd, "printed_scale_exp": 19}) is not None
    assert unit_descriptor_problem({**base_usd, "normalization_factor": float("nan")}) is not None
    assert unit_descriptor_problem({**base_usd, "conversion_authority": "issuer_disclosed_factor", "printed_scale_exp": 0, "normalization_factor": 42.5}, "currency", "USD") is None
    # monetary_currency requires canonical & enforces obs_currency even when obs_unit != "currency"
    assert unit_descriptor_problem({**base_usd, "unit_status": "issuer_specific"}, "currency", "USD") is not None
    assert unit_descriptor_problem(base_usd, "amount", None) is not None
    assert unit_descriptor_problem(base_usd, "amount", "EUR") is not None
    # discrete_count / physical_quantity / compound_physical ALLOW issuer_specific status
    for cat in ("discrete_count", "physical_quantity", "compound_physical"):
        desc = {
            "schema_version": 1, "unit_status": "issuer_specific", "category": cat,
            "unit_code": "active_riders", "currency": None, "printed_scale_exp": 0,
            "normalization_factor": 1, "original_source_representation": "active riders",
            "conversion_authority": "none", "manifest_version": "units@1",
        }
        assert unit_descriptor_problem(desc, "active_riders", None) is None
    # percentage / basis_points / ratio_multiple require canonical
    pct = dict(UNITS_CASES["descriptor_cases"][10]["descriptor"])
    assert unit_descriptor_problem({**pct, "unit_status": "issuer_specific"}, "percent", None) is not None
    # per_unit_financial suffix regex [A-Za-z][A-Za-z0-9_]{0,47} (max 48 chars) + issuer_specific slug support
    per_car = dict(UNITS_CASES["descriptor_cases"][15]["descriptor"])
    assert unit_descriptor_problem({**per_car, "unit_code": "USD_per_" + "a" * 48}, "currency", "USD") is None
    assert unit_descriptor_problem({**per_car, "unit_code": "USD_per_" + "a" * 49}, "currency", "USD") is not None
    assert unit_descriptor_problem({**per_car, "unit_status": "issuer_specific", "unit_code": "rev_per_ride"}, "currency", "USD") is None


def test_s1_r03_and_r04_period_ops_edge_cases():
    # S1-R04: context_rank order & undated sort key sentinel
    assert period_sort_key(PERIODS["pred_2026_q2"])[3] == 1
    assert period_sort_key(PERIODS["std_2025_q1"])[3] == 2
    assert period_sort_key(PERIODS["fdx_2026t_fy"])[3] == 3
    assert period_sort_key(PERIODS["succ_2026_q2"])[3] == 4
    undated_key = period_sort_key(PERIODS["legacy_2026_undated"])
    assert undated_key[:4] == ("9999-12-31", 0, "9999-12-31", 6)

    # S1-R04: duration_comparability two 214d transition periods + instant handling
    t2 = {**PERIODS["fdx_2026t_fy"], "period_start_date": "2024-06-01", "period_end_date": "2024-12-31"}
    assert duration_comparability(PERIODS["fdx_2026t_fy"], t2, "yoy") == "comparable"
    assert duration_comparability(PERIODS["std_2025_q4_instant"], PERIODS["std_2025_q4_instant"]) == "comparable"
    assert duration_comparability(PERIODS["std_2025_q4_instant"], PERIODS["std_2025_q4"]) == "incomparable"
    undated_inst = {**PERIODS["std_2025_q4_instant"], "period_end_date": None, "origin": "legacy"}
    assert duration_comparability(PERIODS["std_2025_q4_instant"], undated_inst) == "unknown"

    # S1-R04: instant_point outer never contains a duration inner
    one_day_dur = {**PERIODS["std_2025_q4"], "period_start_date": "2025-12-31", "period_end_date": "2025-12-31"}
    assert period_containment(PERIODS["std_2025_q4_instant"], one_day_dur) == "not_contains"
    assert period_containment(PERIODS["std_2025_q4_instant"], PERIODS["std_2025_q4_instant"]) == "contains"
    assert period_containment(undated_inst, PERIODS["std_2025_q4_instant"]) == "unknown"

    # S1-R04: undated nonstandard open-ended window matches self
    assert window_applies_to_period(PERIODS["legacy_2026t_undated"], None, PERIODS["legacy_2026t_undated"], "exact_full")

    # S1-R03: residual finds unique superset even when reversed [9M, FY] & refuses when none exists
    assert derivation_period_problem(
        "q4_from_fy_less_9m", PERIODS["std_2025_q4"],
        [{"name": "9M", "period": PERIODS["std_2025_9m"]}, {"name": "FY", "period": PERIODS["std_2025_fy"]}],
    ) is None
    assert derivation_period_problem(
        "q4_from_fy_less_9m", PERIODS["std_2025_q4"],
        [{"name": "Q1", "period": PERIODS["std_2025_q1"]}, {"name": "Q2", "period": PERIODS["std_2025_q2"]}],
    ) is not None

    # S1-R03: ttm_from_quarters requires 4 non-stub quarters
    qs = [{"name": q, "period": PERIODS[f"std_2025_{q.lower()}"]} for q in ("Q1", "Q2", "Q3", "Q4")]
    assert derivation_period_problem("ttm_from_quarters", PERIODS["std_2025_fy"], qs) is None
    assert derivation_period_problem("ttm_from_quarters", PERIODS["std_2025_fy"], qs[:3]) is not None
    assert derivation_period_problem("ttm_from_quarters", PERIODS["fdx_2026t_fy"], qs) is not None

    # S1-R03: latest_snapshot requires len==1 and matching agg rule
    assert derivation_period_problem(
        "latest_snapshot", PERIODS["std_2025_q4_instant"],
        [{"name": "SNAP", "period": PERIODS["std_2025_q4_instant"]}],
        temporal_semantics="point_in_time", temporal_aggregation_rule="latest_snapshot",
    ) is None
    assert derivation_period_problem(
        "latest_snapshot", PERIODS["std_2025_q4_instant"],
        [{"name": "S1", "period": PERIODS["std_2025_q4_instant"]}, {"name": "S2", "period": PERIODS["std_2025_q4_instant"]}],
        temporal_semantics="point_in_time", temporal_aggregation_rule="latest_snapshot",
    ) is not None

    # S1-R03: bridge_reconciled_sum enforces period_change + bridge_reconciled_sum_only
    assert derivation_period_problem(
        "bridge_reconciled_sum", PERIODS["std_2025_fy"], qs,
        temporal_semantics="period_change", temporal_aggregation_rule="bridge_reconciled_sum_only",
    ) is None
    assert derivation_period_problem(
        "bridge_reconciled_sum", PERIODS["std_2025_fy"], qs,
        temporal_semantics="period_change", temporal_aggregation_rule="sum_disjoint_flows",
    ) is not None


def test_s1_r05_printed_parity_cases():
    assert printed_number("($3.45/gal)").number == Decimal("-3.45")
    assert printed_number("(125 bps)").number == Decimal("-125")
    assert printed_number("500 sqft").number == Decimal("500")
    assert printed_number("250 gal").number == Decimal("250")
    assert printed_currencies({"kind": "xbrl", "locator": {"unit": "iso4217:USD/iso4217:EUR"}}) == (set(), False)
    assert printed_scale(
        {"kind": "table", "unit_text": "millions of MWh", "scale_text": None},
        unit_descriptor={"category": "physical_quantity", "unit_code": "MWh"},
    ) == 6
    bps_desc = UNITS_CASES["descriptor_cases"][17]["descriptor"]
    assert printed_value_problem(
        {"kind": "table", "completeness": "reproducible", "printed_text": "125", "unit_text": None},
        "125", "bps", None, None, unit_descriptor=bps_desc,
    ) is not None
    ratio_desc = {
        "schema_version": 1, "unit_status": "canonical", "category": "ratio_multiple",
        "unit_code": "ratio", "currency": None, "printed_scale_exp": 0, "normalization_factor": 1,
        "original_source_representation": "x", "conversion_authority": "none", "manifest_version": "units@1",
    }
    assert printed_value_problem(
        {"kind": "table", "completeness": "reproducible", "printed_text": "25 bps", "unit_text": "bps"},
        "25", "ratio", None, None, unit_descriptor=ratio_desc,
    ) is not None


def test_s1_r08_slotbook_multi_context_and_v3_publication_guard():
    fp_pred = financial_period_id_of(PERIODS["pred_2026_q2"])
    fp_succ = financial_period_id_of(PERIODS["succ_2026_q2"])
    book = SlotBook({
        "slots": [
            {
                "company_id": "co_reorg", "group_key": "seg", "kpi_key": "rev",
                "fiscal_year": "2026", "fiscal_period": "Q2", "basis_ref": "basis:co_reorg:seg:1",
                "definition_ref": "def:co_reorg:seg:rev:1", "value": "100", "unit": "currency", "currency": "USD",
                "head_event_id": "e1", "head_type": "PUBLISH", "observation_id": "obs1",
                "financial_period_id": fp_pred, "slot_period_key": fp_pred,
            },
            {
                "company_id": "co_reorg", "group_key": "seg", "kpi_key": "rev",
                "fiscal_year": "2026", "fiscal_period": "Q2", "basis_ref": "basis:co_reorg:seg:1",
                "definition_ref": "def:co_reorg:seg:rev:1", "value": "200", "unit": "currency", "currency": "USD",
                "head_event_id": "e2", "head_type": "PUBLISH", "observation_id": "obs2",
                "financial_period_id": fp_succ, "slot_period_key": fp_succ,
            },
        ],
        "basis_defaults": [
            {"company_id": "co_reorg", "group_key": "seg", "fiscal_year": "2026", "fiscal_period": "Q2",
             "slot_period_key": fp_succ, "basis_ref": "basis:co_reorg:seg:2"},
        ],
    })
    # Neither context overwrote the other in book.slots
    assert len(book.slots) == 2
    assert book.head("co_reorg", {"group_key": "seg", "kpi_key": "rev", "fiscal_year": "2026", "fiscal_period": "Q2"},
                     "basis:co_reorg:seg:1") is None
    assert book.basis_of("co_reorg", {"group_key": "seg", "kpi_key": "rev", "fiscal_year": "2026", "fiscal_period": "Q2",
                                      "financial_period_id": fp_succ}) == "basis:co_reorg:seg:2"

    # PublicationRequest.build() refuses v3 batch if any observation lacks financial_period_id
    from kpi_extractor.domain.registered_documents import document_ref_of
    sha = "d" * 64
    doc_ref = document_ref_of("co_std", "0000000001-26-000001", "q1.htm", sha)
    reg = {
        "document_ref": doc_ref, "company_id": "co_std", "cik": "0000000001",
        "accession": "0000000001-26-000001", "document": "q1.htm", "document_type": "10-Q", "form": "10-Q",
        "url": "https://www.sec.gov/Archives/edgar/data/1/000000000126000001/q1.htm",
        "content_sha256": sha, "byte_length": 512, "capture": "fixture",
        "disclosed_at": "2025-05-01T21:00:00Z", "disclosed_precision": "second", "disclosed_basis": "edgar_acceptance",
    }
    ev = Evidence(
        locator=TableLocator(table="t1", table_index=0, heading="Rev", section=("Segments",), row_label="Core",
                             row_index=1, column_header=("Q1 2025",), column_index=1, cell_text="$100"),
        printed_text="$100", reader="table", reader_version="1.0", reader_config="sha256:" + "e" * 64,
        source_published_at="2025-05-01T21:00:00Z", source_published_precision="second",
        source_published_confidence="source", completeness="reproducible", disclosure_role="direct",
        document_ref=doc_ref, accession=reg["accession"], document=reg["document"], document_sha256=sha,
        unit_text="USD", scale_text="in millions",
        verification=Verification(reopened_text="$100", reader_version="1.0"),
    )
    req = pub.PublicationRequest(run_id="r3", job="j1", filing=reg["accession"],
                                 filing_currencies={reg["accession"]: "USD"})
    req.register(reg)
    req.add_financial_period(PERIODS["std_2025_q1"])
    ref = req.observe(pub.Observation(
        company_id="co_std", group_key="seg", kpi_key="core", fiscal_year="2025", fiscal_period="Q1",
        period_end="2025-03-31", value=Decimal("100000000"), unit="currency", currency="USD",
        definition_ref="def:co_std:seg:core:1", basis_ref="basis:co_std:seg:1", evidence=(ev,),
    ))
    req.publish(ref)
    with pytest.raises(pub.PublicationBuildError, match="contract_version 3 observations require financial_period_id"):
        req.build()


def test_s1_r10_derive_and_mappings_reuse_compound_xbrl():
    # _is_summable_value does not short-circuit when temporal_semantics is None
    assert not _is_summable_value({"unit": "currency", "temporal_semantics": None, "temporal_aggregation_rule": "latest_snapshot"})
    assert _is_summable_value({"unit": "currency", "temporal_semantics": None, "temporal_aggregation_rule": None})

    # _combine_year_to_date rejects incompatible unit_descriptors, regimes, and 2026T
    mw = UNITS_CASES["descriptor_cases"][13]["descriptor"]
    mwh = UNITS_CASES["descriptor_cases"][14]["descriptor"]
    yr = {"a": {"kpi_key": "a", "fiscal_year": "2025", "value": 100.0, "validation_status": "verified",
                "locator": {"total": 100.0}, "notes": [], "unit_descriptor": mw}}
    src = {"a": {"kpi_key": "a", "fiscal_year": "2025", "value": 70.0, "validation_status": "verified",
                 "locator": {}, "notes": [], "unit_descriptor": mwh}}
    out = _combine_year_to_date(yr, {"a": 70.0}, 70.0, src)
    assert out[0]["validation_status"] == "rejected"

    yr_reg = {"a": {"kpi_key": "a", "fiscal_year": "2025", "value": 100.0, "validation_status": "verified",
                    "locator": {"total": 100.0}, "notes": [], "calendar_regime_id": "cal_1"}}
    src_reg = {"a": {"kpi_key": "a", "fiscal_year": "2025", "value": 70.0, "validation_status": "verified",
                     "locator": {}, "notes": [], "calendar_regime_id": "cal_2"}}
    assert _combine_year_to_date(yr_reg, {"a": 70.0}, 70.0, src_reg)[0]["validation_status"] == "rejected"

    yr_t = {"a": {"kpi_key": "a", "fiscal_year": "2026T", "value": 100.0, "validation_status": "verified",
                  "locator": {"total": 100.0}, "notes": []}}
    assert _combine_year_to_date(yr_t, {"a": 70.0}, 70.0, yr_t)[0]["validation_status"] == "rejected"

    # mappings/reuse.py accepts compound XBRL unit iso4217:USD/utr:gal for USD series
    from kpi_extractor.sources.documents import SourceDocument
    from kpi_extractor.xbrl.evidence import XbrlFact

    raw = b"<ix>3.45</ix>"
    reg = SourceDocument.from_bytes(
        company_id="co_1", cik="0000000001", accession="0000000001-26-000001", document="f.htm",
        document_type="10-Q", form="10-Q", url="https://sec.gov/f.htm", raw=raw,
        disclosed_at="2026-05-01T21:00:00Z", disclosed_precision="second", disclosed_basis="edgar_acceptance",
        capture="fixture",
    )
    xf = XbrlFact(
        concept="co:FuelCostPerGallon", dimensions={}, period={"start": "2026-01-01", "end": "2026-03-31"},
        context_ref="c1", unit_ref="usd_per_gal", unit="iso4217:USD/utr:gal", decimals="2",
        printed_text="3.45", ix=None, fact_id="f1",
    )
    fact = Fact("FuelCostPerGallon", date(2026, 1, 1), date(2026, 3, 31), frozenset(), 3.45, 1.0,
                "iso4217:USD/utr:gal", {"xbrl_fact": xf})
    rec = MappingRecord(
        company_id="co_1", metric_key="metk:fuel", group_key="ops", kpi_key="fuel_per_gal",
        definition_ref="def:co_1:ops:fuel_per_gal:1", basis_ref="basis:co_1:ops:1", source_kind="xbrl",
        locator={"kind": "xbrl", "concepts": ["FuelCostPerGallon"], "members": {}, "side": "report",
                 "concept": "co:FuelCostPerGallon"},
        filing_types=("10-Q",), period_semantics="quarter", unit="USD", state="active",
    )
    item = {**rec.view_item(), "metric_id": "met_1"}
    view = RegistryView(
        company_id="co_1",
        links=[{"group_key": "ops", "kpi_key": "fuel_per_gal", "metric_id": "met_1",
                "definition_ref": "def:co_1:ops:fuel_per_gal:1", "basis_ref": "basis:co_1:ops:1",
                "status": "established", "effective_from": None, "effective_to": None}],
        mappings=[item],
    )
    got = read_later(
        view, item, {"group_key": "ops", "kpi_key": "fuel_per_gal", "unit": "currency", "currency": "USD",
                     "metric_key": rec.metric_key},
        fiscal_year="2026", fiscal_period="Q1", period_end=date(2026, 3, 31),
        accession=reg.accession, facts=[fact], registration=reg, raw=raw,
    )
    assert got.status == "read" and got.value == 3.45
    assert got.row["unit_descriptor"]["category"] == "per_unit_financial"
    assert got.row["unit_descriptor"]["unit_code"] == "USD_per_gallon"


def test_fdt_s1_reviewer_regressions():
    """Regressions for independent FDT-S1 review findings across period_ops, units, and PublicationRequest."""
    # 1. Empty company_id must NEVER be regime-compatible with a non-empty company_id (SQL/TS parity).
    p_empty = FinancialPeriod(
        "", "2026", "Q1", "standard_quarter", "quarter", "regular",
        date(2026, 1, 1), date(2026, 3, 31), "cal_a",
    )
    p_real = FinancialPeriod(
        "co_1", "2026", "Q1", "standard_quarter", "quarter", "regular",
        date(2026, 1, 1), date(2026, 3, 31), "cal_a",
    )
    assert regime_compatibility(p_empty, p_real) == "incompatible"

    # 2. Canonical per_unit_financial code currency must match descriptor currency (EUR + USD_per_share refused).
    bad_eur = {
        "schema_version": 1, "unit_status": "canonical", "category": "per_unit_financial",
        "unit_code": "USD_per_share", "currency": "EUR",
        "numerator": {"category": "monetary_currency", "code": "EUR"},
        "denominator": {"category": "count_items", "code": "share"},
        "printed_scale_exp": 0, "normalization_factor": 1,
        "original_source_representation": "EUR/sh", "conversion_authority": "none", "manifest_version": "units@1",
    }
    assert unit_descriptor_problem(bad_eur, "currency", "EUR") is not None

    # 3. PublicationRequest requires valid UUID attachment_id and produces distinct operation_ids for distinct attachments.
    from kpi_extractor.ops.publication import PublicationBuildError, PublicationRequest
    from kpi_extractor.domain.periods import LegacyPeriodAttachment

    req_bad = PublicationRequest(run_id="r1", job="j1", filing="f1")
    with pytest.raises(PublicationBuildError, match="attachment_id"):
        req_bad.add_legacy_period_attachment(LegacyPeriodAttachment(
            company_id="co_1", fiscal_year="2025", fiscal_period="FY",
            financial_period_id="fp_leg_" + "1" * 32, scope_kind="company_wide",
            attachment_status="structural",
        ))

    r1 = PublicationRequest(run_id="r1", job="j1", filing="f1")
    r1.add_legacy_period_attachment(LegacyPeriodAttachment(
        company_id="co_1", fiscal_year="2025", fiscal_period="FY",
        financial_period_id="fp_leg_" + "1" * 32, scope_kind="qualified",
        attachment_status="structural", group_key="seg1",
        attachment_id="11111111-1111-4111-8111-111111111111",
    ))
    r2 = PublicationRequest(run_id="r1", job="j1", filing="f1")
    r2.add_legacy_period_attachment(LegacyPeriodAttachment(
        company_id="co_1", fiscal_year="2025", fiscal_period="FY",
        financial_period_id="fp_leg_" + "1" * 32, scope_kind="qualified",
        attachment_status="structural", group_key="seg2",
        attachment_id="22222222-2222-4222-8222-222222222222",
    ))
    assert r1.build()["operation_id"] != r2.build()["operation_id"]


