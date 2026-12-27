"""A fourth quarter is the year less nine months only where the figure adds up over quarters, and a fact that carries the
line's members and nothing else is the line's figure (cells from MGM, W, CB, DAL and HWM's 2025 filings)."""
from datetime import date

import pandas as pd

from kpi_extractor.owner.refresh import OwnerLine, OwnerRefresh
from kpi_extractor.owner.resolve import ONE, facts_of, resolve_xbrl
from kpi_extractor.owner.sources import XbrlSource


def _rows(group, kpi, unit, label, figures, year="2025"):
    return [{"group_key": group, "kpi_key": kpi, "fiscal_year": year, "fiscal_period": p, "value": v, "unit": unit,
             "kpi_label": label, "period_end": "2025-12-31"} for p, v in figures.items()]


def _adds_up(rows, unit, label):
    refresh = object.__new__(OwnerRefresh)
    refresh.values = rows
    template = {"unit": unit, "kpi_label": label}
    return refresh._adds_up(OwnerLine(rows[0]["group_key"] if rows else "g", rows[0]["kpi_key"] if rows else "k", template,
                                      date(2025, 9, 30)))


def test_mgms_adr_and_revpar_are_no_sums_so_their_fourth_quarter_is_not_the_year_less_nine_months():
    adr = _rows("kpi_operating", "lvs_adr", "currency", "Las Vegas Strip Resorts: Average Daily Rate",
                {"Q1": 257.0, "Q2": 252.0, "Q3": 236.0, "Q4": 251.0, "FY": 249.0})
    revpar = _rows("kpi_operating", "lvs_revpar", "currency", "Las Vegas Strip Resorts: REVPAR",
                   {"Q1": 242.0, "Q2": 235.0, "Q3": 210.0, "Q4": 228.0, "FY": 229.0})
    assert _adds_up(adr, "currency", "Las Vegas Strip Resorts: Average Daily Rate") is False
    # RevPAR's label names no per-unit price: the owner's own stored year says it.
    assert _adds_up(revpar, "currency", "Las Vegas Strip Resorts: REVPAR") is False


def test_a_count_at_period_end_is_no_sum_and_a_flow_is():
    customers = _rows("kpi_operating", "active_customers", "count", "Active Customers",
                      {"Q1": 21100000.0, "Q2": 21000000.0, "Q3": 21200000.0, "Q4": 21300000.0, "FY": 21000000.0})
    slots = _rows("kpi_operating", "lvs_swin", "currency", "Las Vegas Strip Resorts: Slots Win",
                  {"Q1": 545e6, "Q2": 549e6, "Q3": 570e6, "Q4": 642e6, "FY": 2306e6})
    assert _adds_up(customers, "count", "Active Customers") is False
    assert _adds_up(slots, "currency", "Las Vegas Strip Resorts: Slots Win") is True


def test_with_no_whole_stored_year_the_unit_and_the_label_decide():
    assert _adds_up([], "percent", "Occupancy") is False
    assert _adds_up([], "currency", "Average Daily Rate") is False
    assert _adds_up([], "currency", "Slots Win") is True


def test_a_flow_whose_quarters_were_restated_a_little_still_adds_up():
    # Chubb's North America Commercial segment income: the first-reported quarters sum to 5,507, the year is 7,559.
    income = _rows("segment_income", "nac_i", "currency", "North America Commercial P&C Insurance",
                   {"Q1": 1814e6, "Q2": 1785e6, "Q3": 1908e6, "Q4": 2052e6, "FY": 7559e6})
    assert _adds_up(income, "currency", "North America Commercial P&C Insurance") is True


def _fact(value, **dims):
    row = {"concept": "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax", "numeric_value": value,
           "period_type": "duration", "period_start": "2025-01-01", "period_end": "2025-12-31"}
    row.update({f"dim_{axis}": member for axis, member in dims.items()})
    return row


def test_howmets_fastening_systems_is_the_bare_member_fact_not_the_operating_segments_one():
    # 10-K 0000004281-26-000012: third-party sales 1,745 (the segment member alone); the segment's own total 1,746 is tagged
    # with OperatingSegmentsMember, and intersegment sales (1) with IntersegmentEliminationMember.
    segment = "us-gaap_StatementBusinessSegmentsAxis"
    wrapper = "srt_ConsolidationItemsAxis"
    frame = pd.DataFrame([_fact(1745e6, **{segment: "hwm:FasteningSystemsMember"}),
                          _fact(1746e6, **{segment: "hwm:FasteningSystemsMember", wrapper: "us-gaap:OperatingSegmentsMember"}),
                          _fact(-1e6, **{segment: "hwm:FasteningSystemsMember", wrapper: "us-gaap:IntersegmentEliminationMember"})])
    source = XbrlSource(concepts=["RevenueFromContractWithCustomerExcludingAssessedTax"], ignore=["OperatingSegmentsMember"],
                        members={"StatementBusinessSegmentsAxis": "FasteningSystemsMember"})
    found = resolve_xbrl(facts_of(frame), source, date(2025, 12, 31), "fy")
    assert found.status == ONE and found.value == 1745e6


def test_a_wrapper_fact_alone_still_gives_the_figure():
    segment, wrapper = "us-gaap_StatementBusinessSegmentsAxis", "srt_ConsolidationItemsAxis"
    frame = pd.DataFrame([_fact(1746e6, **{segment: "hwm:FasteningSystemsMember", wrapper: "us-gaap:OperatingSegmentsMember"})])
    source = XbrlSource(concepts=["RevenueFromContractWithCustomerExcludingAssessedTax"], ignore=["OperatingSegmentsMember"],
                        members={"StatementBusinessSegmentsAxis": "FasteningSystemsMember"})
    found = resolve_xbrl(facts_of(frame), source, date(2025, 12, 31), "fy")
    assert found.status == ONE and found.value == 1746e6


def test_a_count_whose_fourth_quarter_no_filing_prints_is_no_sum():
    # NRG prints its customers for the year and the first three quarters; its year less nine months is no quarter.
    home = _rows("kpi_operating", "average_home_customers", "count", "Average Home Customers",
                 {"Q1": 5763000.0, "Q2": 5789000.0, "Q3": 5649000.0, "FY": 5708000.0})
    power = _rows("kpi_operating", "home_electricity_gwh", "count", "Home Electricity Sold",
                  {"Q1": 13303.0, "Q2": 14079.0, "Q3": 17258.0, "FY": 56767.0})
    assert _adds_up(home, "count", "Average Home Customers") is False
    assert _adds_up(power, "count", "Home Electricity Sold") is True
