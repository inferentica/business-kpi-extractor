"""Half-year lines in the owner-locked refresh (owner/refresh.py): a table stored as H1/H2 + FY (BHP: fiscal year to
30 June, half-year results on a 6-K without XBRL, the year on a 20-F with XBRL) is never read for a quarter. The 20-F
adds FY and H2 = FY less the stored H1; a half-year report's H1 is read by hand."""
from datetime import date

import pandas as pd

from kpi_extractor.owner.finder import GapFinder, missing_quarters
from kpi_extractor.owner.refresh import OwnerRefresh, period_kind
from kpi_extractor.owner.resolve import facts_of
from kpi_extractor.sources.base import FilingRef

SEG = "dim_us-gaap_StatementBusinessSegmentsAxis"
SOURCES = {
    "lines": {
        "segments.iron": {"report": {"kind": "xbrl", "concepts": ["Revenues"], "members": {"StatementBusinessSegmentsAxis": "IronOreMember"}}},
        "segments.copper": {"report": {"kind": "xbrl", "concepts": ["Revenues"], "members": {"StatementBusinessSegmentsAxis": "CopperMember"}}},
        "kpi_operating.shipments": {"hand": "shipments are in the operational review's prose"},
    },
    "groups": {"segments": {"report_total": {"kind": "xbrl", "concepts": ["Revenues"], "members": {}}},
               "kpi_operating": {"fy_rows": False}},
}


def _row(group, kpi, year, period, end, value, total=None):
    return {"symbol": "HALF", "group_key": group, "kpi_key": kpi, "fiscal_year": year, "fiscal_period": period,
            "period_end": end, "group_label": "Revenue by Segment" if group == "segments" else "Operating Metrics",
            "group_kind": "revenue_breakdown" if group == "segments" else "metric", "group_order": 0,
            "kpi_label": kpi.title(), "kpi_order": 0, "unit": "currency", "currency": "USD", "value": value,
            "method": "xbrl" if period == "FY" else "ai", "validation_status": "verified", "owner_decision": "confirmed",
            "source_accession": f"acc-{year}{period}", "source_url": "https://www.sec.gov/a.htm",
            "locator": {"total": total} if total is not None else {}}


def _year(year, h1_end, fy_end, iron, copper, shipments):
    """One fiscal year's stored halves (and FY): each tuple is (H1, H2) for the line."""
    rows = []
    for period, end, i in (("H1", h1_end, 0), ("H2", fy_end, 1)):
        rows += [_row("segments", "iron", year, period, end, iron[i], iron[i] + copper[i]),
                 _row("segments", "copper", year, period, end, copper[i], iron[i] + copper[i]),
                 _row("kpi_operating", "shipments", year, period, end, shipments[i])]
    rows += [_row("segments", "iron", year, "FY", fy_end, sum(iron), sum(iron) + sum(copper)),
             _row("segments", "copper", year, "FY", fy_end, sum(copper), sum(iron) + sum(copper))]
    return rows


FY2025 = _year("2025", "2024-12-31", "2025-06-30", (1300.0, 1500.0), (500.0, 550.0), (70.0, 72.0))
H1_2026 = [r for r in _year("2026", "2025-12-31", "2026-06-30", (1400.0, 0.0), (600.0, 0.0), (75.0, 0.0))
           if r["fiscal_period"] == "H1"]


def _fact(value, start, end, seg=None):
    return {"concept": "us-gaap:Revenues", "numeric_value": value, "period_start": start, "period_end": end, SEG: seg}


TWENTY_F = FilingRef("acc-20f-2026", "20-F", date(2026, 9, 10), "periodic_report", "https://www.sec.gov/20f.htm",
                     period_end=date(2026, 6, 30))
YEAR_FACTS = facts_of(pd.DataFrame([
    _fact(4000.0, "2025-07-01", "2026-06-30"), _fact(3000.0, "2025-07-01", "2026-06-30", "bhp:IronOreMember"),
    _fact(1000.0, "2025-07-01", "2026-06-30", "bhp:CopperMember"),
    # The prior year beside it: never taken for this one.
    _fact(3850.0, "2024-07-01", "2025-06-30"), _fact(2800.0, "2024-07-01", "2025-06-30", "bhp:IronOreMember")]))


def _refresh(values, facts=lambda ref: YEAR_FACTS):
    return OwnerRefresh("HALF", {"model": "owner", "version": 1, "sources": SOURCES}, values, {}, facts=facts,
                        document=lambda ref: None)


def _keys(rows):
    return sorted((r["group_key"], r["kpi_key"], r["fiscal_year"], r["fiscal_period"]) for r in rows)


def test_periods_are_told_apart_as_quarters_halves_and_years():
    assert [period_kind(p) for p in ("Q1", "Q4", "H1", "H2", "FY")] == ["quarter", "quarter", "half", "half", "fy"]


def test_a_new_20f_adds_fy_and_h2_as_the_year_less_the_stored_h1_and_no_quarter():
    plan = _refresh(FY2025 + H1_2026).plan([TWENTY_F], [])
    assert _keys(plan.rows) == [("segments", "copper", "2026", "FY"), ("segments", "copper", "2026", "H2"),
                                ("segments", "iron", "2026", "FY"), ("segments", "iron", "2026", "H2")]
    assert not [r for r in plan.rows if r["fiscal_period"].startswith("Q")]
    rows = {(r["kpi_key"], r["fiscal_period"]): r for r in plan.rows}
    assert rows[("iron", "FY")]["value"] == 3000.0 and rows[("iron", "FY")]["method"] == "xbrl"
    h2 = rows[("iron", "H2")]
    assert (h2["value"], h2["method"], h2["period_end"], h2["validation_status"]) == (1600.0, "derived", "2026-06-30", "verified")
    assert rows[("copper", "H2")]["value"] == 400.0
    assert h2["locator"]["derived_as"] == "FY - H1"
    assert [d["period"] for d in h2["locator"]["derived_from"]] == ["2026-FY", "2026-H1"]
    # Tied to the year's total less the H1 total stored with the H1 rows.
    assert h2["locator"]["total"] == 2000.0 and rows[("iron", "FY")]["locator"]["total"] == 4000.0
    assert "H2 2026 = FY 2026 (20-F) less H1 2026 (stored)" in h2["notes"][0]
    # The hand-read line is queued for its half, never for a quarter.
    assert [(h.kpi_key, h.kind, h.fiscal_year, h.fiscal_period) for h in plan.hand] == [("shipments", "hand", "2026", "H2")]
    assert {(f.ref.accession, f.fiscal_period) for f in plan.filings} == {("acc-20f-2026", "H2")}


def test_with_no_h1_stored_the_20f_adds_fy_and_queues_h2_by_hand():
    plan = _refresh(FY2025).plan([TWENTY_F], [])
    assert _keys(plan.rows) == [("segments", "copper", "2026", "FY"), ("segments", "iron", "2026", "FY")]
    queued = {(h.kpi_key, h.kind, h.fiscal_period): h for h in plan.hand}
    assert set(queued) == {("iron", "hand", "H2"), ("copper", "hand", "H2"), ("shipments", "hand", "H2")}
    assert "H1 2026 is not stored" in queued[("iron", "hand", "H2")].reason
    assert {f.status for f in plan.filings} == {"needs_review"}


def test_a_half_year_report_queues_its_h1_by_hand_and_never_a_q2():
    six_k = FilingRef("acc-6k-h1", "6-K", date(2026, 2, 17), "periodic_report", "https://www.sec.gov/6k.htm",
                      period_end=date(2025, 12, 31))
    results = FilingRef("acc-6k-results", "6-K", date(2026, 2, 17), "earnings_release", "https://www.sec.gov/r.htm",
                        period_end=date(2025, 12, 31))
    plan = _refresh(FY2025, facts=lambda ref: None).plan([six_k], [results])
    assert plan.rows == []
    assert sorted((h.kpi_key, h.kind, h.fiscal_year, h.fiscal_period, h.period_end) for h in plan.hand) == [
        ("copper", "hand", "2026", "H1", "2025-12-31"), ("iron", "hand", "2026", "H1", "2025-12-31"),
        ("shipments", "hand", "2026", "H1", "2025-12-31")]
    assert {(f.ref.accession, f.status, f.fiscal_period) for f in plan.filings} == {
        ("acc-6k-h1", "needs_review", "H1"), ("acc-6k-results", "needs_review", "H1")}


def test_an_h1_the_owner_already_stored_is_left_alone():
    six_k = FilingRef("acc-6k-h1", "6-K", date(2026, 2, 17), "periodic_report", "https://www.sec.gov/6k.htm",
                      period_end=date(2025, 12, 31))
    plan = _refresh(FY2025 + H1_2026, facts=lambda ref: None).plan([six_k], [])
    assert plan.rows == [] and plan.hand == []


def test_a_20f_a_year_and_a_half_ahead_is_a_gap_for_the_owner():
    later = FilingRef("acc-20f-2027", "20-F", date(2027, 9, 10), "periodic_report", "https://www.sec.gov/20f.htm",
                      period_end=date(2027, 6, 30))
    plan = _refresh(FY2025 + H1_2026).plan([later], [])
    assert plan.rows == [] and [h.kind for h in plan.hand] == ["gap"]


def test_the_finder_checks_no_quarters_and_no_q4_basis_for_a_half_year_table():
    assert missing_quarters(FY2025 + H1_2026) == []
    finder = GapFinder("HALF", {"model": "owner", "sources": SOURCES}, FY2025 + H1_2026)
    # Nine months that would mix bases with the year, were the table quarterly.
    nine = facts_of(pd.DataFrame([_fact(2000.0, "2025-07-01", "2026-03-31", "bhp:IronOreMember")]))
    assert not [f for f in finder.find(TWENTY_F, YEAR_FACTS, nine) if f.kind == "q4_basis"]


def test_a_quarterly_table_beside_half_year_ones_keeps_its_quarters_and_each_filing_is_recorded_once():
    production = [{**_row("kpi_quarterly", "production", "2026", "Q1", "2025-09-30", 60.0)}]
    sources = {**SOURCES, "lines": {**SOURCES["lines"], "kpi_quarterly.production": {"hand": "in the operational review"}},
               "groups": {**SOURCES["groups"], "kpi_quarterly": {"fy_rows": False}}}
    six_k = FilingRef("acc-6k-h1", "6-K", date(2026, 2, 17), "periodic_report", "https://www.sec.gov/6k.htm",
                      period_end=date(2025, 12, 31))
    plan = OwnerRefresh("HALF", {"model": "owner", "version": 1, "sources": sources}, FY2025 + production, {},
                        facts=lambda ref: None, document=lambda ref: None).plan([six_k], [])
    assert sorted((h.kpi_key, h.fiscal_period) for h in plan.hand) == [
        ("copper", "H1"), ("iron", "H1"), ("production", "Q2"), ("shipments", "H1")]
    assert [(f.ref.accession, f.status) for f in plan.filings] == [("acc-6k-h1", "needs_review")]
