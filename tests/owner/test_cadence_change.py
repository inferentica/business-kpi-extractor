"""Owner-locked refresh: a line that changed cadence, and a line its annual report does not carry (RBC and TD, Q4 FY2026).

RBC's Revenue by Geography stored quarters to FY2017 and only years since; its United States line was never read for FY2026
(the refresh took it for a quarterly line) and the table was held as a "basis change" (hand read 63). RBC's quarterly efficiency
ratio is in its interim reports, not its annual report: the Q4 hand read must not hold the group's other lines."""
from datetime import date

import pandas as pd

from kpi_extractor.owner.line_cadence import quarterly_line_keys
from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.owner.resolve import facts_of
from kpi_extractor.sources.base import FilingRef
from tests.owner.test_owner_refresh import PROD, SEG, _fact, _owner_row, _report

XBRL = lambda concept, **members: {"kind": "xbrl", "concepts": [concept], "members": members}
TABLE = {"kind": "table", "anchor": "Highlights", "row": "Gamma", "scale": 1.0, "column": 1}
SOURCES = {
    "lines": {
        "segments.alpha": {"report": XBRL("Revenues", StatementBusinessSegmentsAxis="AlphaMember")},
        "segments.beta": {"report": XBRL("Revenues", StatementBusinessSegmentsAxis="BetaMember")},
        "segments.gamma": {"interim": TABLE},  # a figure of the interim reports only
        "geo.us": {"report": XBRL("Revenues", ProductOrServiceAxis="UsMember")},
        "geo.ca": {"report": XBRL("Revenues", ProductOrServiceAxis="CaMember")},
    },
    "groups": {"segments": {"report_total": XBRL("Revenues")}, "geo": {"report_total": XBRL("Revenues")}},
}


def _stored():
    rows = []
    for k, v in (("alpha", 600.0), ("beta", 400.0), ("gamma", 5.0)):
        rows.append(_owner_row("segments", k, "2026", "Q3", "2026-09-30", v))
    # Geography: quarters of FY2016 and years since for the United States; years only for Canada.
    for year in range(2016, 2026):
        rows.append(_owner_row("geo", "us", str(year), "FY", f"{year}-12-31", 700.0))
        rows.append(_owner_row("geo", "ca", str(year), "FY", f"{year}-12-31", 300.0))
    for quarter, end in (("Q1", "2016-03-31"), ("Q2", "2016-06-30"), ("Q3", "2016-09-30"), ("Q4", "2016-12-31")):
        rows.append(_owner_row("geo", "us", "2016", quarter, end, 175.0))
    return rows


def _facts(end, start, value, parts):
    rows = [_fact(value, start, end)] + [_fact(v, start, end, seg=f"fake:{k}Member") for k, v in parts.items() if k in ("Alpha", "Beta")]
    rows += [{**_fact(v, start, end), PROD: f"fake:{k}Member"} for k, v in parts.items() if k in ("Us", "Ca")]
    return facts_of(pd.DataFrame(rows))


def test_a_line_whose_quarters_ended_years_ago_is_read_from_its_year():
    annual = _report("acc-2026FY", date(2026, 12, 31), "10-K", date(2027, 2, 20))
    q3 = _report()
    year = _facts("2026-12-31", "2026-01-01", 1000.0, {"Alpha": 600.0, "Beta": 400.0, "Us": 700.0, "Ca": 300.0})
    nine = _facts("2026-09-30", "2026-01-01", 750.0, {"Alpha": 450.0, "Beta": 300.0})
    spec = {"model": "owner", "version": 1, "sources": SOURCES}
    plan = OwnerRefresh("FAKE", spec, _stored(), {"acc-2026Q3": {"accession": "acc-2026Q3", "status": "processed"}},
                        facts=lambda ref: year if ref is annual else nine, document=lambda ref: None).plan([q3, annual], [])
    fy = {(r["group_key"], r["kpi_key"]): r["value"] for r in plan.rows if r["fiscal_period"] == "FY"}
    assert fy[("geo", "us")] == 700.0 and fy[("geo", "ca")] == 300.0
    assert not [h for h in plan.hand if h.group_key == "geo"]


def test_a_line_the_annual_report_does_not_carry_is_read_by_hand_and_holds_no_other_line():
    annual = _report("acc-2026FY", date(2026, 12, 31), "10-K", date(2027, 2, 20))
    q3 = _report()
    year = _facts("2026-12-31", "2026-01-01", 1000.0, {"Alpha": 600.0, "Beta": 400.0, "Us": 700.0, "Ca": 300.0})
    nine = _facts("2026-09-30", "2026-01-01", 750.0, {"Alpha": 450.0, "Beta": 300.0})
    spec = {"model": "owner", "version": 1, "sources": SOURCES}
    plan = OwnerRefresh("FAKE", spec, _stored(), {"acc-2026Q3": {"accession": "acc-2026Q3", "status": "processed"}},
                        facts=lambda ref: year if ref is annual else nine, document=lambda ref: None).plan([q3, annual], [])
    q4 = {r["kpi_key"]: r for r in plan.rows if r["group_key"] == "segments" and r["fiscal_period"] == "Q4"}
    assert q4["alpha"]["validation_status"] == "verified" and q4["beta"]["validation_status"] == "verified"
    assert [(h.kpi_key, h.kind) for h in plan.hand if h.group_key == "segments"] == [("gamma", "hand")]


def test_a_whole_year_without_quarters_makes_a_table_annual():
    """Otis's Revenue by Geography: in every 10-Q until Q4 2024, since then in the 10-K alone."""
    quarters = [{"group_key": "geo", "kpi_key": "us", "fiscal_period": "Q4", "period_end": "2024-12-31", "owner_decision": "confirmed"}]
    year = lambda end: {**quarters[0], "fiscal_period": "FY", "period_end": end}
    assert quarterly_line_keys([*quarters, year("2024-12-31")]) == {"geo.us"}
    assert quarterly_line_keys([*quarters, year("2024-12-31"), year("2025-12-31")]) == set()
    # Beside a line still given by quarter, a line that stopped is no annual line.
    beside = {**quarters[0], "kpi_key": "ca", "period_end": "2025-12-31"}
    assert quarterly_line_keys([*quarters, year("2025-12-31"), beside]) == {"geo.us", "geo.ca"}
    # A year stored before its fourth quarter leaves the line quarterly.
    third = {**quarters[0], "fiscal_period": "Q3", "period_end": "2025-09-30"}
    assert quarterly_line_keys([*quarters, third, year("2025-12-31")]) == {"geo.us"}
