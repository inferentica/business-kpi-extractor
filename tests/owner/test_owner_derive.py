"""The backfill's derivation (owner/derive.py): a line's source is the fact or cell that gives the owner's stored figures
in their own filings, proven on every quarter checked; a figure nothing gives is listed for the owner, never guessed."""
import gzip
from datetime import date
from pathlib import Path

import pandas as pd

from kpi_extractor.documents.document import parse_document
from kpi_extractor.owner.derive import Evidence, derive_line, table_candidates, xbrl_candidates
from kpi_extractor.owner.refresh import OwnerLine
from kpi_extractor.owner.resolve import facts_of
from kpi_extractor.owner.sources import TableSource, XbrlSource

FIXTURES = Path(__file__).parent / "fixtures"
SEG, CONS = "dim_us-gaap_StatementBusinessSegmentsAxis", "dim_srt_ConsolidationItemsAxis"


def _fact(value, start, end, seg=None, cons=None):
    return {"concept": "us-gaap:Revenues", "numeric_value": value, "period_start": start, "period_end": end, SEG: seg, CONS: cons}


def _row(year, period, end, value):
    return {"group_key": "segments", "kpi_key": "isg", "fiscal_year": year, "fiscal_period": period, "period_end": end, "value": value}


def _line():
    return OwnerLine("segments", "isg", {"group_kind": "revenue_breakdown"}, date(2026, 7, 31))


def test_an_xbrl_source_is_proven_on_every_quarter_and_drops_a_wrapper_member():
    # The filer wraps the segment in OperatingSegmentsMember in one report and not in the other: the source ignores it.
    q2 = facts_of(pd.DataFrame([_fact(31782e6, "2026-05-02", "2026-07-31", "dell:InfrastructureSolutionsGroupMember", "us-gaap:OperatingSegmentsMember"),
                                _fact(46971e6, "2026-05-02", "2026-07-31")]))
    q1 = facts_of(pd.DataFrame([_fact(28000e6, "2026-01-31", "2026-05-01", "dell:InfrastructureSolutionsGroupMember")]))
    evidence = [Evidence(_row("2027", "Q2", "2026-07-31", 31782e6), None, q2, None),
                Evidence(_row("2027", "Q1", "2026-05-01", 28000e6), None, q1, None)]
    assert xbrl_candidates(evidence[0])[0] == XbrlSource(concepts=["Revenues"], members={
        "StatementBusinessSegmentsAxis": "InfrastructureSolutionsGroupMember"}, ignore=["OperatingSegmentsMember"])
    result = derive_line(_line(), [], evidence)
    assert result.mapping.report.members == {"StatementBusinessSegmentsAxis": "InfrastructureSolutionsGroupMember"}
    assert result.checked == 2 and result.problem is None


def test_a_release_cell_is_found_by_its_table_row_and_column():
    document = parse_document(gzip.open(FIXTURES / "dell_q3fy27_8k_ex991.htm.gz", "rt").read(), "https://www.sec.gov/x.htm")
    evidence = Evidence(_row("2027", "Q3", "2026-10-30", 41974e6), None, None, document)
    found = table_candidates(evidence)
    assert found and found[0].row == "Total\\ ISG\\ net\\ revenue" and found[0].scale == 1e6
    # A repeated label is pinned to its section: Dell's "Corporate and other" is in both reconciliations.
    other = table_candidates(Evidence(_row("2027", "Q3", "2026-10-30", 77e6), None, None, document))
    assert other and all(source.section and "revenue" in source.section for source in other if source.row == "Corporate\\ and\\ other")


def test_a_figure_no_fact_or_cell_gives_is_listed_for_the_owner():
    document = parse_document(gzip.open(FIXTURES / "dell_q3fy27_8k_ex991.htm.gz", "rt").read(), "https://www.sec.gov/x.htm")
    # Dell's AI orders ($60.2 billion) are a sentence in the CEO's comment, in no table.
    result = derive_line(_line(), [Evidence(_row("2027", "Q3", "2026-10-30", 60.2e9), None, None, document)], [])
    assert result.mapping is None and "no release table cell" in result.problem


def test_a_hand_written_mapping_is_checked_and_kept_never_replaced():
    document = parse_document(gzip.open(FIXTURES / "dell_q3fy27_8k_ex991.htm.gz", "rt").read(), "https://www.sec.gov/x.htm")
    mine = TableSource(anchor="Segment Information", row="Total ISG net revenue", scale=1e6)
    from kpi_extractor.owner.sources import LineMapping
    result = derive_line(_line(), [Evidence(_row("2027", "Q3", "2026-10-30", 41974e6), None, None, document)], [],
                         LineMapping(release=mine))
    assert result.mapping.release == mine and result.checked == 1


def test_anchors_reject_contact_footers_and_columns_select_pivoted_segments():
    html = """<html><body>
    <p>Contact: investor.relations@example.com Example, Inc. Consolidated Statements of Income (In thousands) (Unaudited)</p>
    <table>
      <tr><td></td><td colspan="2">Three Months Ended October 31,</td></tr>
      <tr><td></td><td>2026</td><td>2025</td></tr>
      <tr><td>Service revenues</td><td>$ 1,020,882</td><td>$ 991,845</td></tr>
      <tr><td>Vehicle sales</td><td>190,062</td><td>163,185</td></tr>
    </table>
    <p>""" + ("Consolidated Balance Sheets and Consolidated Statements of Cash Flows supplemental notes. " * 6) + """Example, Inc. Segments Information (In thousands) (Unaudited)</p>
    <table>
      <tr><td></td><td colspan="3">Three Months Ended October 31, 2026</td></tr>
      <tr><td></td><td>United States</td><td>International</td><td>Total</td></tr>
      <tr><td>Service revenues</td><td>$ 863,462</td><td>$ 157,420</td><td>$ 1,020,882</td></tr>
      <tr><td>Vehicle sales</td><td>113,571</td><td>76,491</td><td>190,062</td></tr>
      <tr><td>Total service revenues and vehicle sales</td><td>977,033</td><td>233,911</td><td>1,210,944</td></tr>
      <tr><td>Operating income</td><td>$ 303,643</td><td>$ 60,781</td><td>$ 364,424</td></tr>
    </table>
    </body></html>"""
    document = parse_document(html, "https://www.sec.gov/ex99.htm")

    # 1. Income statement line anchors on the real caption, never the email/contact footer.
    svc = table_candidates(Evidence(_row("2027", "Q1", "2026-10-31", 1020882e3), None, None, document))
    assert svc
    assert svc[0].anchor == "Consolidated\\ Statements\\ of\\ Income"

    # 2. Column-pivoted segment lines derive a column_header and resolve uniquely.
    from kpi_extractor.owner.resolve import ONE, resolve_table
    for val, expected_col, expected_row in [
        (863462e3, "United States", "Service revenues"),
        (157420e3, "International", "Service revenues"),
        (977033e3, "United States", "Total service revenues and vehicle sales"),
        (233911e3, "International", "Total service revenues and vehicle sales"),
        (303643e3, "United States", "Operating income"),
        (60781e3, "International", "Operating income"),
    ]:
        cands = table_candidates(Evidence(_row("2027", "Q1", "2026-10-31", val), None, None, document))
        assert cands, f"no candidate for {expected_row} / {expected_col}"
        src = cands[0]
        assert src.column_header is not None and expected_col.replace(" ", "\\ ") in src.column_header
        assert "Segments" in src.anchor
        got = resolve_table(document, src, date(2026, 10, 31), "quarter")
        assert got.status == ONE and got.value == val


def test_backfill_total_pairs_checks_all_members_and_falls_back_to_period_sum():
    from kpi_extractor.owner.backfill import _total_pairs
    from kpi_extractor.owner.derive import derive_total

    q2 = facts_of(pd.DataFrame([
        _fact(2171.5e6, "2026-05-03", "2026-08-01", "mrvl:DataCenterMember"),
        _fact(567.8e6, "2026-05-03", "2026-08-01", "mrvl:CommunicationsAndOtherMember"),
        _fact(2739.3e6, "2026-05-03", "2026-08-01"),
    ]))
    q1 = facts_of(pd.DataFrame([
        _fact(1832.7e6, "2026-02-01", "2026-05-02", "mrvl:DataCenterMember"),
        _fact(585.1e6, "2026-02-01", "2026-05-02", "mrvl:CommunicationsAndOtherMember"),
        _fact(2417.8e6, "2026-02-01", "2026-05-02"),
    ]))

    def mk(kpi, year, period, end, val, loc=None):
        return {
            "group_key": "end_market", "group_kind": "revenue_breakdown", "kpi_key": kpi,
            "fiscal_year": year, "fiscal_period": period, "period_end": end, "value": val,
            "owner_decision": "confirmed", "validation_status": "verified", "locator": loc or {},
        }

    # Case 1: only second member carries locator.total (first member lacks it).
    rows_partial = [
        mk("dc", "2027", "Q2", "2026-08-01", 2171.5e6),
        mk("comm_other", "2027", "Q2", "2026-08-01", 567.8e6, {"total": 2739.3e6}),
        mk("dc", "2027", "Q1", "2026-05-02", 1832.7e6),
        mk("comm_other", "2027", "Q1", "2026-05-02", 585.1e6, {"total": 2417.8e6}),
    ]
    ev_partial = {
        "end_market.dc": {"report": [Evidence(rows_partial[0], None, q2, None), Evidence(rows_partial[2], None, q1, None)]},
        "end_market.comm_other": {"report": [Evidence(rows_partial[1], None, q2, None), Evidence(rows_partial[3], None, q1, None)]},
    }
    pairs1 = _total_pairs("end_market", ["end_market.dc", "end_market.comm_other"], ev_partial, rows_partial, "report")
    assert len(pairs1) == 2
    tot1 = derive_total("end_market", {}, pairs1, {}, "report", None)
    assert tot1 == XbrlSource(concepts=["Revenues"], members={}, ignore=[])

    # Case 2: neither recent quarter carries locator.total -> falls back to confirmed period sum.
    rows_none = [
        mk("dc", "2027", "Q2", "2026-08-01", 2171.5e6),
        mk("comm_other", "2027", "Q2", "2026-08-01", 567.8e6),
        mk("dc", "2027", "Q1", "2026-05-02", 1832.7e6),
        mk("comm_other", "2027", "Q1", "2026-05-02", 585.1e6),
    ]
    ev_none = {
        "end_market.dc": {"report": [Evidence(rows_none[0], None, q2, None), Evidence(rows_none[2], None, q1, None)]},
        "end_market.comm_other": {"report": [Evidence(rows_none[1], None, q2, None), Evidence(rows_none[3], None, q1, None)]},
    }
    pairs2 = _total_pairs("end_market", ["end_market.dc", "end_market.comm_other"], ev_none, rows_none, "report")
    assert [round(t) for _, t in pairs2] == [2739300000, 2417800000]
    tot2 = derive_total("end_market", {}, pairs2, {}, "report", None)
    assert tot2 == XbrlSource(concepts=["Revenues"], members={}, ignore=[])


def test_a_group_total_includes_the_lines_that_stopped_reporting():
    """MDT's segment operating profit: Diabetes stopped after Q3 FY2026, but that quarter's printed total of the reportable
    segments still includes it, so the total is proven on every checked quarter only when stopped lines count in the sum.
    Without a total the refresh holds the table whenever the filing tags another member ("other operating segments")."""
    from kpi_extractor.owner.backfill import _total_pairs
    from kpi_extractor.owner.derive import derive_total

    def oi(value, start, end, seg=None, cons="us-gaap:OperatingSegmentsMember"):
        return {"concept": "us-gaap:OperatingIncomeLoss", "numeric_value": value, "period_start": start, "period_end": end,
                SEG: seg, CONS: cons}

    q1 = facts_of(pd.DataFrame([oi(1033e6, "2026-04-25", "2026-07-31", "mdt:CardiovascularMember"),
                                oi(793e6, "2026-04-25", "2026-07-31", "mdt:NeuroscienceGroupMember"),
                                oi(485e6, "2026-04-25", "2026-07-31", "mdt:MedicalSurgicalMember"),
                                oi(2311e6, "2026-04-25", "2026-07-31"),
                                oi(3100e6, "2026-04-25", "2026-07-31", cons=None)]))  # consolidated operating income
    q3 = facts_of(pd.DataFrame([oi(899e6, "2025-10-25", "2026-01-23", "mdt:CardiovascularMember"),
                                oi(57e6, "2025-10-25", "2026-01-23", "mdt:DiabetesGroupMember"),
                                oi(737e6, "2025-10-25", "2026-01-23", "mdt:NeuroscienceGroupMember"),
                                oi(499e6, "2025-10-25", "2026-01-23", "mdt:MedicalSurgicalMember"),
                                oi(2192e6, "2025-10-25", "2026-01-23"),
                                oi(2900e6, "2025-10-25", "2026-01-23", cons=None)]))

    def mk(kpi, year, period, end, val):
        return {"group_key": "segment_income", "group_kind": "revenue_breakdown", "kpi_key": kpi, "fiscal_year": year,
                "fiscal_period": period, "period_end": end, "value": val, "owner_decision": "confirmed",
                "validation_status": "verified", "locator": {}}

    rows = [mk("cv_oi", "2027", "Q1", "2026-07-31", 1033e6), mk("ns_oi", "2027", "Q1", "2026-07-31", 793e6),
            mk("ms_oi", "2027", "Q1", "2026-07-31", 485e6),
            mk("cv_oi", "2026", "Q3", "2026-01-23", 899e6), mk("diab_oi", "2026", "Q3", "2026-01-23", 57e6),
            mk("ns_oi", "2026", "Q3", "2026-01-23", 737e6), mk("ms_oi", "2026", "Q3", "2026-01-23", 499e6)]
    current = ["segment_income.cv_oi", "segment_income.ns_oi", "segment_income.ms_oi"]  # diab_oi stopped: not a current line
    evidence = {"segment_income.cv_oi": {"report": [Evidence(rows[0], None, q1, None), Evidence(rows[3], None, q3, None)]},
                "segment_income.ns_oi": {"report": [Evidence(rows[1], None, q1, None), Evidence(rows[5], None, q3, None)]},
                "segment_income.ms_oi": {"report": [Evidence(rows[2], None, q1, None), Evidence(rows[6], None, q3, None)]}}
    pairs = _total_pairs("segment_income", current, evidence, rows, "report")
    assert sorted(round(total) for _, total in pairs) == [2192000000, 2311000000]  # the Q3 sum counts Diabetes
    source = derive_total("segment_income", {}, pairs, {}, "report", None)
    assert source == XbrlSource(concepts=["OperatingIncomeLoss"], members={"ConsolidationItemsAxis": "OperatingSegmentsMember"},
                                ignore=[])
