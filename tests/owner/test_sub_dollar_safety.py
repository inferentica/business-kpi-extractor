"""Sub-dollar measurement safety (owner/periods.py, resolve.py, validate.py, derive.py, measure.py, restated.py).

Sub-dollar unit metrics (e.g. LUV RASM/CASM $0.1772/$0.1855, FSLR ASP $0.305/W) must never:
- falsely match unrelated zero-valued or distant monetary XBRL facts via a $1.00 or $0.50 tolerance floor;
- be truncated to 2 decimal places (0.1772 -> 0.18, 0.305 -> 0.30);
- fail to authorize scale=0.01 when a table row/header explicitly states cents.
"""
from datetime import date

import pandas as pd
import pytest

from kpi_extractor.documents.document import Document, Table, parse_document
from kpi_extractor.owner.derive import Evidence, _resolves, _same, derive_line, table_candidates, xbrl_candidates
from kpi_extractor.owner.measure import cents_stated, concept_problem, xbrl_unit_problem
from kpi_extractor.owner.periods import differs, differs_from_printed, printed_step
from kpi_extractor.owner.refresh import OwnerLine, OwnerRefresh
from kpi_extractor.owner.resolve import MANY, ONE, Fact, Found, facts_of, resolve_table, resolve_xbrl
from kpi_extractor.owner.restated import restated
from kpi_extractor.owner.sources import TableSource, XbrlSource
from kpi_extractor.owner.validate import check, source_problems, stated_scales
from kpi_extractor.sources.base import FilingRef

Q3_END = date(2026, 9, 30)


def _metric_row(kpi: str, label: str, value: float, unit: str = "currency", **more) -> dict:
    return {
        "symbol": "TEST",
        "group_key": "kpi_operating",
        "group_label": "Operating Metrics",
        "group_kind": "metric",
        "group_order": 0,
        "kpi_key": kpi,
        "kpi_label": label,
        "kpi_order": 0,
        "fiscal_year": "2026",
        "fiscal_period": "Q3",
        "period_end": Q3_END.isoformat(),
        "unit": unit,
        "currency": "USD" if unit == "currency" else None,
        "value": value,
        "method": "table",
        "validation_status": "verified",
        "owner_decision": "confirmed",
        **more,
    }


def _xbrl_frame(*rows: dict) -> list[Fact]:
    return facts_of(pd.DataFrame(list(rows)))


def _oci_hedge_zero(seg: str | None = None) -> dict:
    row = {
        "concept": "us-gaap:OtherComprehensiveIncomeLossCashFlowHedgeGainLossReclassificationBeforeTax",
        "numeric_value": 0.0,
        "period_start": "2026-07-01",
        "period_end": "2026-09-30",
        "unit_ref": "usd",
        "decimals": "-6",
    }
    if seg:
        row["dim_us-gaap_DerivativeInstrumentRiskAxis"] = seg
    return row


# --- 1. differs(), printed_step(), differs_from_printed(), restated() ------------------------------------------------

@pytest.mark.parametrize("a, b", [
    (0.1772, 0.0),
    (0.1855, 0.0),
    (0.305, 0.0),
    (0.1772, 0.1855),
    (0.1772, 0.18),
    (0.1772, 0.1773),
    (0.305, 0.30),
    (0.305, 0.306),
    (-0.1772, 0.0),
    (-0.1772, 0.1772),
    (1.0, 0.0),
    (0.0, 1.0),
])
def test_differs_distinguishes_sub_dollar_and_zero_values(a, b):
    assert differs(a, b)
    assert not _same(a, b)


@pytest.mark.parametrize("a, b", [
    (0.1772, 0.1772),
    (0.1772, 17.72 * 0.01),
    (0.305, 30.5 * 0.01),
    (0.0, 0.0),
    (850.0, 850.5),
    (1_000_000.0, 1_000_050.0),
    (10_000_000_000.0, 10_000_500_000.0),
])
def test_differs_preserves_equality_and_ordinary_monetary_tolerance(a, b):
    assert not differs(a, b)


def test_differs_still_flags_ordinary_monetary_gaps():
    assert differs(851.5, 850.0)
    assert differs(1_000_000.0, 1_000_200.0)


def test_printed_step_and_differs_from_printed_handle_cents_and_sub_dollar():
    rasm = {"value": 0.1772, "locator": {"value_text": "17.72"}}
    asp = {"value": 0.305, "locator": {"value_text": "30.5"}}
    asp_dollar = {"value": 0.305, "locator": {"value_text": "$0.305"}}
    assert printed_step(rasm) == pytest.approx(0.0001)
    assert printed_step(asp) == pytest.approx(0.001)
    assert printed_step(asp_dollar) == pytest.approx(0.001)
    assert printed_step({"value": 0.1772}) == 0.0
    assert printed_step({"value": 0.0}) == 0.0
    assert printed_step({"value": 5.0, "locator": {"quote": "500 stores"}}) == 1.0

    assert differs_from_printed(0.1855, rasm)
    assert differs_from_printed(0.0, rasm)
    assert not differs_from_printed(0.17724, rasm)
    assert differs_from_printed(0.1855, {"value": 0.1772})
    assert differs_from_printed(0.1772, {"value": 0.0})
    assert differs_from_printed(0.305, {"value": 0.0})


def test_restated_detects_sub_dollar_changes_and_preserves_large_amounts():
    assert restated(0.1855, 0.1772, 0.01)
    assert restated(0.1855, 0.1772, 1.0)
    assert restated(0.1772, 0.0, 0.01)
    assert not restated(0.1772, 0.1772, 0.01)
    assert not restated(0.305, 0.305, 0.01)
    # Ordinary monetary behavior unchanged
    assert not restated(1_665_400_000.0, 1_665_000_000.0, 1_000_000.0)
    assert restated(1_699_000_000.0, 1_665_000_000.0, 1_000_000.0)


# --- 2. resolve_xbrl() / resolve_table() precision preservation ------------------------------------------------------

def test_resolve_table_preserves_four_decimal_precision_for_cents_and_sub_dollar():
    html = """<html><body>
    <p>Operating Statistics ($ in millions, except per share and unit data)</p>
    <table>
      <tr><td></td><td>Three Months Ended September 30, 2026</td><td>Three Months Ended September 30, 2025</td></tr>
      <tr><td>Operating revenue per ASM (RASM) (cents)</td><td>17.72</td><td>16.95</td></tr>
      <tr><td>CASM (cents)</td><td>18.55</td><td>17.80</td></tr>
      <tr><td>Average selling price (cents/W)</td><td>30.5</td><td>29.8</td></tr>
      <tr><td>Direct ASP ($/W)</td><td>$0.305</td><td>$0.298</td></tr>
    </table>
    </body></html>"""
    doc = parse_document(html, "https://www.sec.gov/ex99.htm")

    rasm = resolve_table(doc, TableSource(anchor="Operating Statistics", row=r"Operating revenue per ASM \(RASM\) \(cents\)",
                                          scale=0.01, unit="count"), Q3_END, "quarter")
    casm = resolve_table(doc, TableSource(anchor="Operating Statistics", row=r"CASM \(cents\)",
                                          scale=0.01, unit="count"), Q3_END, "quarter")
    asp_cents = resolve_table(doc, TableSource(anchor="Operating Statistics", row=r"Average selling price \(cents/W\)",
                                               scale=0.01, unit="count"), Q3_END, "quarter")
    asp_direct = resolve_table(doc, TableSource(anchor="Operating Statistics", row=r"Direct ASP \(\$/W\)",
                                                scale=1.0, unit="count"), Q3_END, "quarter")

    assert rasm.status == ONE and rasm.value == 0.1772
    assert casm.status == ONE and casm.value == 0.1855
    assert asp_cents.status == ONE and asp_cents.value == 0.305
    assert asp_direct.status == ONE and asp_direct.value == 0.305


def test_resolve_xbrl_preserves_sub_dollar_precision_and_detects_ambiguity():
    facts = _xbrl_frame(
        {"concept": "luv:RevenuePerAvailableSeatMile", "numeric_value": 0.1772,
         "period_start": "2026-07-01", "period_end": "2026-09-30", "unit_ref": "usd"},
        {"concept": "fslr:AverageSellingPricePerWatt", "numeric_value": 0.305,
         "period_start": "2026-07-01", "period_end": "2026-09-30", "unit_ref": "usd"},
        {"concept": "luv:CostPerAvailableSeatMile", "numeric_value": 0.1772,
         "period_start": "2026-07-01", "period_end": "2026-09-30", "unit_ref": "usd"},
        {"concept": "luv:OperatingCostPerAvailableSeatMile", "numeric_value": 0.1765,
         "period_start": "2026-07-01", "period_end": "2026-09-30", "unit_ref": "usd"},
    )
    rasm = resolve_xbrl(facts, XbrlSource(concepts=["RevenuePerAvailableSeatMile"]), Q3_END, "quarter")
    asp = resolve_xbrl(facts, XbrlSource(concepts=["AverageSellingPricePerWatt"]), Q3_END, "quarter")
    assert rasm.status == ONE and rasm.value == 0.1772
    assert asp.status == ONE and asp.value == 0.305

    # Two distinct sub-dollar facts (0.1772 and 0.1765) must NOT collapse to 0.18
    casm = resolve_xbrl(facts, XbrlSource(concepts=["CostPerAvailableSeatMile", "OperatingCostPerAvailableSeatMile"]),
                        Q3_END, "quarter")
    assert casm.status == MANY and "0.1765" in casm.reason and "0.1772" in casm.reason


# --- 3. stated_scales(), cents_stated(), derive.table_candidates() ---------------------------------------------------

def test_cents_rows_and_headers_authorize_scale_0_01_and_derive():
    html = """<html><body>
    <p>Operating Statistics ($ in millions, except per share and unit data)</p>
    <table>
      <tr><td></td><td>Three Months Ended September 30, 2026</td><td>Units</td></tr>
      <tr><td>Operating revenue per ASM (RASM) (cents)</td><td>17.72</td><td></td></tr>
      <tr><td>CASM (cents)</td><td>18.55</td><td></td></tr>
      <tr><td>Average selling price</td><td>30.5</td><td>cents/W</td></tr>
      <tr><td>Total operating revenue</td><td>6,800</td><td></td></tr>
    </table>
    </body></html>"""
    doc = parse_document(html, "https://www.sec.gov/ex99.htm")

    for kpi, label, value in [
        ("rasm", "RASM", 0.1772),
        ("casm", "CASM", 0.1855),
        ("asp", "Average selling price", 0.305),
    ]:
        ev = Evidence(_metric_row(kpi, label, value), None, None, doc)
        cands = table_candidates(ev)
        assert cands, f"expected cents candidate for {kpi}"
        src = cands[0]
        assert src.scale == 0.01 and src.unit == "count"
        got = resolve_table(doc, src, Q3_END, "quarter")
        assert got.status == ONE and got.value == value
        assert check(ev.row, src, got, doc) == []

    # Cents stored directly in cents (17.72) keeps working at scale=1.0
    rasm_cents_stored = Evidence(_metric_row("rasm", "RASM", 17.72), None, None, doc)
    cands_cents = table_candidates(rasm_cents_stored)
    assert any(c.scale == 1.0 for c in cands_cents)


def test_non_cents_rows_reject_scale_0_01():
    html = """<html><body>
    <p>Summary Results</p>
    <table>
      <tr><td></td><td>Three Months Ended September 30, 2026</td></tr>
      <tr><td>Incentive revenue</td><td>17.72</td></tr>
      <tr><td>Data center percent</td><td>30.5</td></tr>
    </table>
    </body></html>"""
    doc = parse_document(html, "https://www.sec.gov/ex99.htm")
    table = next(iter(doc.tables.values()))
    assert not cents_stated(table, 1, 1)
    assert 0.01 not in stated_scales(doc, table, 1, 1)
    assert not cents_stated(table, 2, 1)
    assert 0.01 not in stated_scales(doc, table, 2, 1)

    bad_src = TableSource(anchor="Summary Results", row="Incentive revenue", scale=0.01, unit="count")
    got = resolve_table(doc, bad_src, Q3_END, "quarter")
    problems = check(_metric_row("incentive", "Incentive revenue", 0.1772), bad_src, got, doc)
    assert any("0.01" in p and "nothing in its table states" in p for p in problems)
    assert not table_candidates(Evidence(_metric_row("incentive", "Incentive revenue", 0.1772), None, None, doc))


# --- 4. Negative XBRL safety: zero monetary facts cannot match sub-dollar metrics ------------------------------------

@pytest.mark.parametrize("kpi, label, value", [
    ("rasm", "RASM", 0.1772),
    ("casm", "CASM", 0.1855),
    ("asp", "Average selling price per watt", 0.305),
])
def test_unrelated_zero_xbrl_monetary_fact_cannot_match_sub_dollar_metrics(kpi, label, value):
    facts = _xbrl_frame(_oci_hedge_zero(), _oci_hedge_zero("luv:FuelHedgeMember"))
    row = _metric_row(kpi, label, value)
    ev = Evidence(row, None, facts, None)

    assert xbrl_candidates(ev) == []

    bad_src = XbrlSource(concepts=["OtherComprehensiveIncomeLossCashFlowHedgeGainLossReclassificationBeforeTax"])
    assert _resolves(bad_src, ev) is False
    got = resolve_xbrl(facts, bad_src, Q3_END, "quarter")
    problems = check(row, bad_src, got, None)
    assert any("dash or zero" in p for p in problems)

    # Even derivation fails cleanly instead of binding to the zero fact
    line = OwnerLine("kpi_operating", kpi, row, Q3_END)
    result = derive_line(line, [], [ev])
    assert result.mapping is None


def test_oci_hedge_reclassification_is_rejected_even_if_nonzero_and_member_tagged():
    line = _metric_row("rasm", "Operating revenue per ASM", 0.1772)
    src = XbrlSource(
        concepts=["OtherComprehensiveIncomeLossCashFlowHedgeGainLossReclassificationBeforeTax"],
        members={"DerivativeInstrumentRiskAxis": "FuelHedgeMember"},
    )
    assert concept_problem(line, src) is not None
    assert any("not the measure" in p for p in source_problems(line, src, concept=True))

    # A genuine OCI line still passes via affinity
    oci_line = _metric_row("oci_hedge", "Other comprehensive income cash flow hedge reclassification", 12_000_000.0)
    assert concept_problem(oci_line, src) is None


def test_xbrl_unit_compatibility_checks():
    assert xbrl_unit_problem(_metric_row("rev", "Revenue", 100.0, "currency"), "shares") is not None
    assert xbrl_unit_problem(_metric_row("rev", "Revenue", 100.0, "currency"), "pure") is not None
    assert xbrl_unit_problem(_metric_row("stores", "Stores", 100.0, "count"), "usd") is not None
    assert xbrl_unit_problem(_metric_row("margin", "Gross Margin", 42.0, "percent"), "usd") is not None
    # Valid combinations remain allowed (including edgartools' "number" unit_ref for percentages)
    assert xbrl_unit_problem(_metric_row("rev", "Revenue", 100.0, "currency"), "usd") is None
    assert xbrl_unit_problem(_metric_row("margin", "Gross Margin", 42.0, "percent"), "number") is None
    assert xbrl_unit_problem(_metric_row("stores", "Stores", 100.0, "count"), "number") is None


# --- 5. OwnerRefresh guards on sub-dollar metrics --------------------------------------------------------------------

def test_owner_refresh_holds_shared_cell_and_flags_zero_differs_on_sub_dollar_rows():
    doc = parse_document(
        """<html><body><p>Operating Statistics</p><table>
        <tr><td></td><td>Three Months Ended September 30, 2026</td></tr>
        <tr><td>RASM (cents)</td><td>17.72</td></tr>
        </table></body></html>""",
        "https://www.sec.gov/ex99.htm",
    )
    shared_src = {"kind": "table", "anchor": "Operating Statistics", "row": r"RASM \(cents\)", "scale": 0.01, "unit": "count"}
    stored = [
        _metric_row("rasm", "RASM", 0.1772, fiscal_period="Q2", period_end="2026-06-30"),
        _metric_row("casm", "CASM", 0.1855, fiscal_period="Q2", period_end="2026-06-30"),
    ]
    spec = {
        "model": "owner",
        "sources": {
            "lines": {
                "kpi_operating.rasm": {"release": shared_src},
                "kpi_operating.casm": {"release": shared_src, "named": "shared-cell test"},
            },
            "groups": {"kpi_operating": {"fy_rows": False}},
        },
    }
    release = FilingRef("acc-q3", "8-K", date(2026, 10, 25), "earnings_release", "https://www.sec.gov/q3.htm",
                        period_end=Q3_END)
    plan = OwnerRefresh("LUV", spec, stored, {}, facts=lambda ref: None, document=lambda ref: doc).plan([], [release])
    written = {row["kpi_key"]: row for row in plan.rows}
    assert set(written) == {"rasm", "casm"}
    assert all(row["validation_status"] == "needs_review" for row in written.values())
    assert all(any("same cell" in note for note in row["notes"]) for row in written.values())

    # Owner-decided sub-dollar row (0.1772) compared against a zero-valued XBRL fact queues a `differs` hand read
    stored_q3 = [_metric_row("rasm", "RASM", 0.1772, fiscal_period="Q3", period_end="2026-09-30")]
    xbrl_spec = {
        "model": "owner",
        "sources": {
            "lines": {
                "kpi_operating.rasm": {
                    "report": {"kind": "xbrl", "concepts": ["OtherComprehensiveIncomeLossCashFlowHedgeGainLossReclassificationBeforeTax"]},
                },
            },
            "groups": {"kpi_operating": {"fy_rows": False}},
        },
    }
    report = FilingRef("acc-10q", "10-Q", date(2026, 10, 28), "periodic_report", "https://www.sec.gov/q3-10q.htm",
                       period_end=Q3_END)
    plan2 = OwnerRefresh("LUV", xbrl_spec, stored_q3, {}, facts=lambda ref: _xbrl_frame(_oci_hedge_zero()),
                         document=lambda ref: None).plan([report], [])
    assert any(h.kind == "differs" and h.kpi_key == "rasm" for h in plan2.hand)
