"""Percent and count lines read by code (owner/derive.py, owner/resolve.py): a percent tagged as a fraction of one, a count
row in a table "in millions, except ..." volumes, a deduction printed in parentheses, a figure over its own 52 weeks, and a
percent cell. Fixtures are trimmed from the filings themselves: SharkNinja's Q3 2026 10-Q XBRL, Rivian's Q3 2026 10-Q and
FY2025 10-K, Dollar Tree's Q3 FY2026 release (8-K of 2026-11-24)."""
import gzip
import json
from datetime import date
from pathlib import Path

import pandas as pd

from kpi_extractor.documents.document import parse_document
from kpi_extractor.owner.derive import Evidence, table_candidates, xbrl_candidates
from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.owner.resolve import NONE, ONE, facts_of, resolve_table, resolve_xbrl
from kpi_extractor.owner.sources import OwnerSources, TableSource, XbrlSource, parse_sources
from kpi_extractor.sources.base import FilingRef

FIXTURES = Path(__file__).parent / "fixtures"
Q3_2026 = date(2026, 9, 30)


def _doc(name):
    return parse_document(gzip.open(FIXTURES / name, "rt").read(), f"https://www.sec.gov/{name}")


def _sn_facts():
    return facts_of(pd.DataFrame(json.loads((FIXTURES / "sn_q3_2026_10q_facts.json").read_text())["facts"]))


def _row(kpi, value, unit, end="2026-09-30", period="Q3", year="2026"):
    return {"group_key": "kpi_operating", "kpi_key": kpi, "fiscal_year": year, "fiscal_period": period, "period_end": end,
            "value": value, "unit": unit}


# --- 1. a percent tagged as a fraction ----------------------------------------------------------------------------------

def test_a_percent_line_maps_to_its_fraction_tagged_fact_times_100():
    facts = _sn_facts()
    us = xbrl_candidates(Evidence(_row("us_share", 61.9, "percent"), None, facts, None))
    assert us[0] == XbrlSource(concepts=["ConcentrationRiskPercentage1"], scale=100.0, members={
        "ConcentrationRiskByTypeAxis": "GeographicConcentrationRiskMember",
        "ConcentrationRiskByBenchmarkAxis": "RevenueFromContractWithCustomerMember", "StatementGeographicalAxis": "US"})
    assert resolve_xbrl(facts, us[0], Q3_2026, "quarter").value == 61.9
    uk = xbrl_candidates(Evidence(_row("uk_share", 13.6, "percent"), None, facts, None))
    assert uk[0].members["StatementGeographicalAxis"] == "GB" and resolve_xbrl(facts, uk[0], Q3_2026, "quarter").value == 13.6
    # The nine months' 61.4% is another fact: the quarter's source never reads it.
    assert resolve_xbrl(facts, us[0], Q3_2026, "ytd").value == 61.4


def test_a_percent_line_takes_no_fact_merely_within_half_a_point():
    facts = _sn_facts()
    # 62.3 is within the amounts' 0.5 of nothing tagged; within a tenth of no fraction x 100 either (61.9 is 0.4 off).
    assert xbrl_candidates(Evidence(_row("us_share", 62.3, "percent"), None, facts, None)) == []
    # A currency line is matched as before: no fraction is scaled for it, and its source stores no scale.
    revenue = next(f for f in facts if f.concept == "RevenueFromContractWithCustomerExcludingAssessedTax" and not f.dims
                   and f.start == date(2026, 7, 1))
    found = xbrl_candidates(Evidence(_row("revenue", revenue.value, "currency"), None, facts, None))
    assert found[0].scale == 1.0 and "scale" not in found[0].model_dump(exclude_none=True)


def test_stored_sources_without_a_scale_still_parse_and_dump_unchanged():
    raw = {"lines": {"segments.isg": {"report": {"kind": "xbrl", "concepts": ["Revenues"], "members": {}},
                                      "release": {"kind": "table", "anchor": "Segment", "row": "ISG", "scale": 1e6}}}}
    sources, problem = parse_sources(raw)
    assert problem is None and sources.lines["segments.isg"].report.scale == 1.0
    dumped = json.loads(sources.model_dump_json(exclude_none=True))["lines"]["segments.isg"]
    assert "scale" not in dumped["report"] and "unit" not in dumped["release"]
    assert OwnerSources.model_validate(json.loads(sources.model_dump_json(exclude_none=True))) == sources


# --- 2. count rows in a table "in millions" -----------------------------------------------------------------------------

def test_rivian_volumes_map_to_the_except_clause_table_and_read_in_the_10k():
    quarter, annual = _doc("rivn_q3_2026_10q_volumes.htm.gz"), _doc("rivn_fy2025_10k_volumes.htm.gz")
    found = table_candidates(Evidence(_row("production", 19751, "count"), None, None, quarter))
    source = found[0]
    assert source.unit == "count" and source.scale == 1.0 and source.anchor.startswith("except")
    assert resolve_table(quarter, source, Q3_2026, "quarter").value == 19751
    # The same anchor finds the 10-K's tables ("except production and delivery volume"): FY and the nine months give Q4.
    year = resolve_table(annual, source, date(2025, 12, 31), "fy")
    nine = resolve_table(quarter, source, date(2025, 9, 30), "ytd")
    assert (year.status, year.value, nine.value) == (ONE, 42284, 31310)
    delivery = table_candidates(Evidence(_row("deliveries", 19248, "count"), None, None, quarter))[0]
    assert resolve_table(annual, delivery, date(2025, 12, 31), "fy").value == 42247


def test_an_amount_source_still_refuses_a_table_of_another_scale():
    quarter = _doc("rivn_q3_2026_10q_volumes.htm.gz")
    amount = TableSource(anchor="except production", row="Production volume", scale=1.0)  # the old, amount reading
    found = resolve_table(quarter, amount, Q3_2026, "quarter")
    assert found.status == NONE and found.basis and "scale" in found.reason


def test_rivian_q4_production_is_the_10k_year_less_the_q3_reports_nine_months():
    quarter, annual = _doc("rivn_q3_2026_10q_volumes.htm.gz"), _doc("rivn_fy2025_10k_volumes.htm.gz")
    source = table_candidates(Evidence(_row("production", 19751, "count"), None, None, quarter))[0]
    stored = [{**_row("production", value, "count", end, period, "2025"), "symbol": "RIVN", "group_label": "Operating Metrics",
               "group_kind": "metric", "group_order": 0, "kpi_label": "Vehicles produced", "kpi_order": 0, "currency": None,
               "method": "table", "validation_status": "verified", "owner_decision": "confirmed",
               "source_accession": f"q-{period}", "source_url": "https://www.sec.gov/a.htm"}
              for period, end, value in (("Q1", "2025-03-31", 8640), ("Q2", "2025-06-30", 5979), ("Q3", "2025-09-30", 10720))]
    q3 = FilingRef("q-Q3", "10-Q", date(2025, 11, 4), "periodic_report", "https://www.sec.gov/q3.htm", period_end=date(2025, 9, 30))
    tenk = FilingRef("k-FY", "10-K", date(2026, 2, 12), "periodic_report", "https://www.sec.gov/k.htm", period_end=date(2025, 12, 31))
    spec = {"model": "owner", "version": 1, "sources": {
        "lines": {"kpi_operating.production": {"report": json.loads(source.model_dump_json(exclude_none=True))}},
        "groups": {"kpi_operating": {"fy_rows": True}}}}
    # The Q3 2025 report's nine months are the Q3 2026 10-Q's year-ago column here (the same table, the same figures).
    plan = OwnerRefresh("RIVN", spec, stored, {"q-Q3": {"accession": "q-Q3", "status": "processed"}},
                        facts=lambda ref: [], document=lambda ref: annual if ref is tenk else quarter).plan([q3, tenk], [])
    rows = {r["fiscal_period"]: r for r in plan.rows}
    assert rows["FY"]["value"] == 42284 and rows["Q4"]["value"] == 42284 - 31310 and rows["Q4"]["method"] == "derived"


# --- Dollar Tree: store counts, a deduction, a 52-week figure, a percent cell -----------------------------------------

def test_dollar_tree_store_count_closings_and_sales_per_square_foot():
    release = _doc("dltr_q3_2026_8k_ex991.htm.gz")
    count = table_candidates(Evidence(_row("store_count", 9511, "count", "2026-10-31"), None, None, release))[0]
    assert count.unit == "count" and resolve_table(release, count, date(2026, 10, 31), "quarter").value == 9511
    # "Closings (9)": nine stores closed, a deduction printed in parentheses.
    closings = table_candidates(Evidence(_row("closings", 9, "count", "2026-10-31"), None, None, release))[0]
    assert closings.sign == -1 and resolve_table(release, closings, date(2026, 10, 31), "quarter").value == 9
    assert resolve_table(release, closings, date(2026, 10, 31), "ytd").value == 43
    # Sales per square foot is printed under "52 Weeks Ended" only: the quarter's figure is the 52 weeks to its end.
    per_foot = table_candidates(Evidence(_row("sales_per_sq_ft", 244, "currency", "2026-10-31"), None, None, release))[0]
    assert per_foot.span == "fy" and resolve_table(release, per_foot, date(2026, 10, 31), "quarter").value == 244


def test_dollar_tree_same_store_sales_is_read_from_its_percent_cell():
    release = _doc("dltr_q3_2026_8k_ex991.htm.gz")
    comps = table_candidates(Evidence(_row("comps", 4.6, "percent", "2026-10-31"), None, None, release))[0]
    assert comps.unit == "percent" and comps.column == 1 and "Key Operating Results" in comps.anchor.replace("\\", "")
    assert resolve_table(release, comps, date(2026, 10, 31), "quarter").value == 4.6
    # A negative percent in parentheses: operating income's change, (10.1)%.
    change = TableSource(anchor=comps.anchor, row="Operating Income", column=2, unit="percent")
    assert resolve_table(release, change, date(2026, 10, 31), "quarter").value == -10.1


def test_a_percent_lines_fourth_quarter_is_never_the_year_less_nine_months():
    facts = _sn_facts()
    source = xbrl_candidates(Evidence(_row("us_share", 61.9, "percent"), None, facts, None))[0]
    stored = [{**_row("us_share", value, "percent", end, period), "symbol": "SN", "group_label": "Revenue by Country",
               "group_kind": "metric", "group_order": 0, "kpi_label": "United States", "kpi_order": 0, "currency": None,
               "method": "xbrl", "validation_status": "verified", "owner_decision": "confirmed",
               "source_accession": f"q-{period}", "source_url": "https://www.sec.gov/a.htm"}
              for period, end, value in (("Q1", "2026-03-31", 60.0), ("Q2", "2026-06-30", 62.0), ("Q3", "2026-09-30", 61.9))]
    q3 = FilingRef("q-Q3", "10-Q", date(2026, 11, 4), "periodic_report", "https://www.sec.gov/q3.htm", period_end=Q3_2026)
    tenk = FilingRef("k-FY", "10-K", date(2027, 2, 20), "periodic_report", "https://www.sec.gov/k.htm", period_end=date(2026, 12, 31))
    spec = {"model": "owner", "version": 1, "sources": {
        "lines": {"kpi_operating.us_share": {"report": json.loads(source.model_dump_json(exclude_none=True))}},
        "groups": {"kpi_operating": {"fy_rows": True}}}}
    plan = OwnerRefresh("SN", spec, stored, {"q-Q3": {"accession": "q-Q3", "status": "processed"}},
                        facts=lambda ref: facts, document=lambda ref: None).plan([q3, tenk], [])
    assert not any(r["fiscal_period"] == "Q4" for r in plan.rows)
    assert any(h.kpi_key == "us_share" and h.fiscal_period == "Q4" for h in plan.hand)


def test_a_line_stored_as_zero_in_every_quarter_gets_no_source():
    from kpi_extractor.owner.derive import derive_line
    from kpi_extractor.owner.refresh import OwnerLine
    release = _doc("dltr_q3_2026_8k_ex991.htm.gz")
    line = OwnerLine("kpi_operating", "rebannered", {"group_kind": "metric"}, date(2026, 10, 31))
    # "Stores converted from Family Dollar —": a dash, like every other dash in the release.
    result = derive_line(line, [Evidence(_row("rebannered", 0, "count", "2026-10-31"), None, None, release)], [])
    assert result.mapping is None and "0" in result.problem


def test_a_metric_groups_other_tagged_members_are_known_when_derived():
    from kpi_extractor.owner.backfill import _known_members
    from kpi_extractor.owner.derive import LineResult
    from kpi_extractor.owner.sources import LineMapping
    facts = _sn_facts()
    sources = {key: xbrl_candidates(Evidence(_row(key, value, "percent"), None, facts, None))[0]
               for key, value in (("us", 61.9), ("uk", 13.6))}
    results = {f"kpi_operating.{key}": LineResult(f"kpi_operating.{key}", LineMapping(report=source)) for key, source in sources.items()}
    evidence = {key: {"report": [Evidence(_row("us", 61.9, "percent"), None, facts, None)], "release": []} for key in results}
    rows = [{"group_key": "kpi_operating", "group_kind": "metric"}]
    known = _known_members("kpi_operating", list(results), results, evidence, rows, None)
    assert known == ["EuropeMember", "NorthAmericaMember"]
    # A breakdown's unmapped members are left for the owner.
    assert _known_members("kpi_operating", list(results), results, evidence, [{"group_key": "kpi_operating",
                          "group_kind": "revenue_breakdown"}], None) == []


def test_a_caption_starting_with_net_is_an_anchor_and_a_contacts_title_is_not():
    from kpi_extractor.owner.derive import _BAD_ANCHOR
    assert not _BAD_ANCHOR.search("Net sales in our product categories were as follows")
    assert _BAD_ANCHOR.search("net") and _BAD_ANCHOR.search("SVP, Chief Communications Officer")
