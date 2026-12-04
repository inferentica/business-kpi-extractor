"""A line's source must be the line's (owner/validate.py), not just a cell or fact that holds its figure: SNOW's customer
counts read its non-GAAP EPS row (0.62 x 1,000 = 620, Q3 FY2027), EMR's revenue lines its EPS at a billion, DIS's
percent lines a dash in a table "in millions". Scaled rows that state their scale keep passing (ABNB's nights in
millions, ELV's membership in thousands)."""
import gzip
from datetime import date
from pathlib import Path

import pytest

from kpi_extractor.documents.document import Table, parse_document
from kpi_extractor.owner.derive import Evidence, _resolves, derive_line, table_candidates
from kpi_extractor.owner.refresh import OwnerRefresh, OwnerLine
from kpi_extractor.owner.resolve import resolve_table
from kpi_extractor.owner.sources import LineMapping, TableSource, XbrlSource
from kpi_extractor.owner.validate import affinity, check, shared_cells, source_problems, stated_scales, tolerance
from kpi_extractor.sources.base import FilingRef

FIXTURES = Path(__file__).parent / "fixtures"


def _doc(name):
    return parse_document(gzip.open(FIXTURES / name, "rt").read(), "https://www.sec.gov/x.htm")


def _row(label, unit, end, value, key="k", year="2026", period="Q3"):
    return {"symbol": "FAKE", "group_key": "kpi_operating", "kpi_key": key, "kpi_label": label, "unit": unit,
            "fiscal_year": year, "fiscal_period": period, "period_end": end, "value": value, "group_kind": "metric"}


SNOW_EPS = TableSource(anchor=r"GAAP\ to\ Non\-GAAP\ Reconciliations",
                       row=r"Non\-GAAP\ net\ income\ per\ share\ attributable\ to\ Snowflake\ Inc\.\ common\ stockholders—basic",
                       scale=1000)
SNOW_1M = "Customers with Trailing 12-month Product Revenue Greater than $1 Million"


# --- rejections ---------------------------------------------------------------------------------------------------------

def test_snow_customer_counts_never_read_the_eps_row():
    document = _doc("snow_q3fy27_8k_ex991_recon.htm.gz")
    got = resolve_table(document, SNOW_EPS, date(2026, 10, 31), "quarter")
    assert got.status == "one" and got.value == 620  # $0.62 at the table's thousands
    evidence = Evidence(_row(SNOW_1M, "count", "2026-10-31", 906), None, None, document)
    # 620 was within half a thousand of 906: the old test took it. To the cell's own cent it is not.
    assert tolerance("$0.62", 1000, 906) == 5
    assert _resolves(SNOW_EPS, evidence) is False
    problems = check(evidence.row, SNOW_EPS, got, document)
    assert any("per-share" in p for p in problems) and any("shares no word" in p for p in problems)
    assert not table_candidates(evidence)


def test_a_stored_eps_source_is_dropped_on_derivation_not_kept():
    document = _doc("snow_q3fy27_8k_ex991_recon.htm.gz")
    line = OwnerLine("kpi_operating", "m_1m", _row(SNOW_1M, "count", "2026-10-31", 906), date(2026, 10, 31))
    result = derive_line(line, [Evidence(_row(SNOW_1M, "count", "2026-10-31", 906), None, None, document)], [],
                         LineMapping(release=SNOW_EPS, balance=True))
    assert result.mapping is None
    assert any("stored release source dropped" in note for note in result.notes)


def test_the_refresh_holds_two_lines_on_one_eps_cell():
    # SNOW Q3 FY2027: both customer counts mapped to the EPS row, as stored before PR 224.
    document = _doc("snow_q3fy27_8k_ex991_recon.htm.gz")
    sources = {"lines": {"kpi_operating.m_1m": {"release": SNOW_EPS.model_dump(), "balance": True},
                         "kpi_operating.m_g2k": {"release": SNOW_EPS.model_dump(), "balance": True}},
               "groups": {"kpi_operating": {"fy_rows": False}}}
    stored = [{**_row(SNOW_1M, "count", "2026-07-31", 880, "m_1m", "2027", "Q2"), "owner_decision": "confirmed",
               "validation_status": "verified", "group_label": "Operating Metrics"},
              {**_row("Forbes Global 2000 Customers", "count", "2026-07-31", 829, "m_g2k", "2027", "Q2"),
               "owner_decision": "confirmed", "validation_status": "verified", "group_label": "Operating Metrics"}]
    release = FilingRef("0001640147-26-000046", "8-K", date(2026, 12, 2), "earnings_release",
                        "https://www.sec.gov/fy2027q3earnings.htm", period_end=date(2026, 10, 31))
    plan = OwnerRefresh("SNOW", {"model": "owner", "sources": sources}, stored, {}, facts=lambda ref: None,
                        document=lambda ref: document).plan([], [release])
    written = {row["kpi_key"]: row for row in plan.rows}
    assert set(written) == {"m_1m", "m_g2k"}
    for row in written.values():
        assert row["value"] == 620 and row["validation_status"] == "needs_review"
        assert any("fails its check" in note for note in row["notes"])


def test_emr_revenue_lines_never_read_its_eps_at_a_billion():
    document = _doc("emr_q3fy26_8k_ex991_ebita.htm.gz")
    europe = _row("Europe", "currency", "2026-06-30", 861e6)
    # The table states no scale: its EPS ($1.28) read at a billion was within half a billion of Europe's $861 million.
    assert not table_candidates(Evidence(europe, None, None, document))
    source = TableSource(anchor=r"EBITA,\ adjusted", row=r"GAAP\ earnings\ from\ continuing\ operations\ per\ share", scale=1e9)
    got = resolve_table(document, source, date(2026, 6, 30), "quarter")
    problems = check(europe, source, got, document)
    assert any("per-share" in p for p in problems) and any("shares no word" in p for p in problems)
    # $1.28 is $1.28 billion only to its printed cent: $5 million, never half a billion.
    assert abs(got.value - 861e6) > tolerance("1.28", 1e9, 861e6)
    assert _resolves(source, Evidence(europe, None, None, document)) is False


def test_dis_percent_lines_never_read_a_dash():
    document = _doc("dis_q3fy25_10q_rates.htm.gz")
    attendance = _row("Domestic Parks Attendance Change", "percent", "2025-06-28", 0.0)
    source = TableSource(anchor=r"CONSOLIDATED\ FINANCIAL\ STATEMENTS", row=r"Interest\ rate", scale=1e6)
    got = resolve_table(document, source, date(2025, 6, 28), "quarter")
    assert got.status == "one" and got.value == 0
    # A dash agrees with a stored zero and proves nothing; the row is no percent and names no attendance.
    assert _resolves(source, Evidence(attendance, None, None, document)) is None
    problems = check({**attendance, "value": 3.0}, source, got, document)
    assert any("percent line read from a amount row" in p for p in problems)
    assert any("dash or zero" in p for p in problems)
    assert not table_candidates(Evidence(attendance, None, None, document))


def test_a_dash_on_a_line_stored_as_zero_is_that_zero():
    html = """<html><body><p>Consolidated Statements of Income (in millions)</p><table>
      <tr><td></td><td>Three Months Ended June 30, 2026</td></tr>
      <tr><td>Other revenues</td><td>—</td></tr>
      <tr><td>Total revenues</td><td>1,300</td></tr></table></body></html>"""
    document = parse_document(html, "https://www.sec.gov/x.htm")
    source = TableSource(anchor=r"Statements\ of\ Income", row=r"Other\ revenues", scale=1e6)
    got = resolve_table(document, source, date(2026, 6, 30), "quarter")
    line = {**_row("Other Revenues", "currency", "2026-06-30", 0.0), "group_kind": "revenue_breakdown"}
    assert got.status == "one" and got.value == 0
    assert check(line, source, got, document) == []
    # A line with a figure, or with none to compare, is not proven by a dash.
    for value in (3e6, None):
        assert any("dash or zero" in p for p in check({**line, "value": value}, source, got, document))


def test_elv_membership_never_reads_operating_gain():
    document = _doc("elv_q3_2026_8k_gain.htm.gz")
    medicaid = _row("Medical Membership, Medicaid", "count", "2026-09-30", 8220e3)
    source = TableSource(anchor=r"0\ billion\ of\ Board\ approved\ share\ repurchase\ authorization\ remaining",
                         row=r"Operating\ Gain1", scale=1e9)
    got = resolve_table(document, source, date(2026, 9, 30), "quarter")
    assert any("money row" in p for p in check(medicaid, source, got, document))


def test_percent_lines_never_take_a_count_or_per_share_fact():
    growth = _row("Organic Sales Growth, Beauty", "percent", "2026-09-30", 3.0)
    segments = XbrlSource(concepts=["NumberOfReportableSegments"])
    assert any("no percent" in p for p in source_problems(growth, segments))
    comp = _row("Comparable Sales", "percent", "2026-09-30", 0.23)
    dividends = XbrlSource(concepts=["CommonStockDividendsPerShareCashPaid"])
    assert any("per-share" in p for p in source_problems(comp, dividends))
    assert not source_problems(comp, XbrlSource(concepts=["ConcentrationRiskPercentage1"], scale=100), named="owner")


def test_money_lines_never_take_a_percent_fact():
    # HON 2026-12-03: Corporate revenue re-derived onto RevenueFromContractWithCustomerPercentage.
    corporate = _row("Corporate and All Other", "currency", "2026-06-30", 5e6)
    share = XbrlSource(concepts=["RevenueFromContractWithCustomerPercentage"], members={"ProductOrServiceAxis": "ServiceMember"})
    assert any("percent fact" in p for p in source_problems(corporate, share, named="owner"))
    assert not source_problems(corporate, XbrlSource(concepts=["RevenueFromContractWithCustomerExcludingAssessedTax"],
                                                     members={"ConsolidationItemsAxis": "CorporateAndReconcilingItemsMember"}))


# --- legitimate scaled rows keep passing -------------------------------------------------------------------------------

def test_abnb_nights_in_millions_still_pass():
    document = _doc("abnb_q3_2026_10q_nights.htm.gz")
    nights = _row("Nights and Seats Booked (formerly Nights and Experiences Booked)", "count", "2026-09-30", 155e6)
    source = TableSource(anchor=r"%\ Change", row=r"Nights\ and\ Seats\ Booked", scale=1e6)
    assert _resolves(source, Evidence(nights, None, None, document)) is True
    got = resolve_table(document, source, date(2026, 9, 30), "quarter")
    assert check(nights, source, got, document) == []
    # The table's "(in millions, except percentages)" states the scale: 155 is 155 million nights, to the million.
    table = next(iter(document.tables.values()))
    assert 1e6 in stated_scales(document, table, 2, 2) and 1e9 not in stated_scales(document, table, 2, 2)


def test_elv_membership_in_thousands_still_passes():
    document = _doc("elv_q3_2026_10q_membership.htm.gz")
    for label, key, value, row in (("Medical Membership, Medicaid", "medicaid", 8220e3, r"Medicaid"),
                                   ("Total Medical Membership", "total", 44882e3, r"Total\ Medical\ Membership")):
        source = TableSource(anchor=r"%\ Change" if key == "medicaid" else r"September\ 30", row=row, scale=1000)
        evidence = Evidence(_row(label, "count", "2026-09-30", value, key), None, None, document)
        assert _resolves(source, evidence) is True
        got = resolve_table(document, source, date(2026, 9, 30), "quarter")
        assert check(evidence.row, source, got, document) == []


def _table(caption, header, label, cell):
    return Table("T0", caption, [["", *header], [label, cell]])


@pytest.mark.parametrize("company, caption, label, cell, line, unit, scale, unstated", [
    ("CCL", "", "Passengers carried (in thousands)", "3,512", "Passengers Carried", "count", 1e3, 1e9),
    ("DAL", "(in millions, except per share data)", "Revenue passenger miles (millions)", "65,987", "Revenue Passenger Miles", "count", 1e6, 1e9),
    ("UAL", "", "Available seat miles (ASMs) (millions)", "82,430", "Available Seat Miles", "count", 1e6, 1e9),
    ("RDDT", "", "Daily Active Uniques (DAUq) (in millions)", "116.0", "Daily Active Uniques", "count", 1e6, 1e9),
    ("PINS", "", "Monthly Active Users (in millions)", "600", "Global MAUs", "count", 1e6, 1e9),
    ("HUM", "(in thousands)", "Individual Medicare Advantage", "5,600", "Individual Medicare Advantage Membership", "count", 1e3, 1e9),
    ("KMI", "", "Natural gas transport volumes (BBtu/d)", "45,880", "Natural Gas Transport Volumes", "count", 1.0, 1e6),
    ("VZ", "", "Wireless retail postpaid connections (in thousands)", "146,000", "Wireless Retail Postpaid Connections", "count", 1e3, 1e9),
    ("CVX", "", "Net oil-equivalent production (MBOE/d)", "4,000", "Net Oil-Equivalent Production", "count", 1e3, 1e9),
    ("ODFL", "", "LTL shipments (000s)", "2,800", "LTL Shipments", "count", 1e3, 1e9),
    ("PM", "", "Cigarette shipment volume (million units)", "155,000", "Cigarette Shipment Volume", "count", 1e6, 1e9),
    ("UNP", "", "Total carloads (000)", "2,000", "Total Carloads", "count", 1e3, 1e9),
])
def test_rows_that_state_their_scale_pass_and_no_other_scale_does(company, caption, label, cell, line, unit, scale, unstated):
    table = _table(caption, ["Three Months Ended September 30, 2026"], label, cell)
    scales = stated_scales(None, table, 1, 1)
    assert scale in scales and unstated not in scales, company
    row = _row(line, unit, "2026-09-30", 1.0)
    assert affinity(line, label), company
    source = TableSource(anchor="x", row=label, scale=scale, unit="count" if not caption else "amount")
    assert source_problems(row, source) == [], company


def test_tolerance_is_the_cells_own_digit():
    assert tolerance("133.6", 1e6, 133.6e6) == pytest.approx(0.05e6)
    assert tolerance("1,234", 1e6, 1234e6) == 0.5e6
    assert tolerance("0.62", 1000, 620) == 5


def test_names_fold_synonyms_codes_and_short_forms():
    assert affinity("Outside the United States", "Non-U.S.")
    assert affinity("Annual Recurring Revenue", "ARR")
    assert affinity("Rest of World", "Other countries")
    assert affinity("McLane", "Mc Lane Company")
    assert affinity("Other (excluding Foxtel)", "Other")
    assert not affinity("Japan", "Debt incurred (repaid)")
    assert not affinity("Advertising", "Share-based compensation activity")
    # A generic row is named by its heading or header.
    assert affinity("Midstream", "Revenues", "Midstream: three months ended")
    assert not affinity("Midstream", "Revenues", "Consolidated")


def test_an_owner_named_source_clears_only_the_name_check():
    line = _row("Bitcoins Sold", "count", "2026-09-30", 100)
    source = XbrlSource(concepts=["CryptoAssetNumberOfUnitsSale"])
    assert any("shares no word" in p for p in source_problems(line, source))
    assert source_problems(line, source, named="MSTR tags bitcoins sold as crypto asset units sold (owner 2026-12-03)") == []
    eps = TableSource(anchor="x", row=r"Diluted\ EPS")
    assert any("per-share" in p for p in source_problems(line, eps, named="any"))


def test_lines_on_one_cell_are_found():
    class R:
        def __init__(self, table, row, col):
            self.found = type("F", (), {"status": "one", "locator": {"table": table, "row": row, "col": col}})()
            self.ref = type("Ref", (), {"accession": "a"})()
    shared = shared_cells({"g.a": R("T5", 136, 2), "g.b": R("T5", 136, 2), "g.c": R("T5", 137, 2)})
    assert shared == {"g.a": "g.b", "g.b": "g.a"}


def test_a_percent_column_marked_on_its_first_figure_passes():
    # MO 2026-12-03: retail shares print "13.1%" for Copenhagen, then "5.1" for Skoal.
    table = Table(id="T1", rows=[["", "Retail Share", ""], ["", "September 30, 2026", "September 30, 2025"],
                                 ["Copenhagen", "13.1%", "15.7%"], ["Skoal", "5.1", "6.0"]], context="oral tobacco")
    from kpi_extractor.owner import validate
    line = _row("Skoal Retail Share", "percent", "2026-09-30", 5.1)
    source = TableSource(anchor="Retail\\ Share", row="Skoal")

    class Found:
        status, value, locator = "one", 5.1, {"table": "T1", "row": 3, "col": 1}

    class Doc:
        tables = {"T1": table}
    assert not any("no percent" in p for p in validate.check(line, source, Found(), Doc()))
