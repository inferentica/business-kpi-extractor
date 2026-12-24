"""Breakdowns tied at their release, table reads marked as code reads, and year-end-only lines (VEEV, 2026-12-04).

VEEV's Q3 FY2027 release rows were all right, yet sat "to review" until its 10-Q: its type and product groups had a report
total only, so nothing tied a release-read figure. The backfill now finds such groups (owner/validate.py group_problems)
and derives the release's own total; the refresh marks a table-read figure as read by code; and a customer count the
owner stores at year end only is asked for in a fourth quarter alone."""
from datetime import date

import pandas as pd

from kpi_extractor.documents.document import parse_document
from kpi_extractor.owner.derive import Evidence, derive_total
from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.owner.resolve import facts_of
from kpi_extractor.owner.sources import TableSource, parse_sources
from kpi_extractor.owner.validate import group_problems
from kpi_extractor.sources.base import FilingRef

PROD = "dim_srt_ProductOrServiceAxis"


def _release_html(caption: str, end: str, sub: str, ps: str, total: str) -> str:
    return f"""<html><body>
    <p>VEEVA-LIKE SYSTEMS INC. {caption} (In thousands, except per share data) (Unaudited)</p>
    <table>
      <tr><td></td><td>Three months ended {end}</td><td>Three months ended {end.replace('2026', '2025')}</td></tr>
      <tr><td>Revenues:</td><td></td><td></td></tr>
      <tr><td>Subscription</td><td>$ {sub}</td><td>$ 600,000</td></tr>
      <tr><td>Professional services and other</td><td>{ps}</td><td>100,000</td></tr>
      <tr><td>Total revenues</td><td>{total}</td><td>700,000</td></tr>
      <tr><td>Cost of revenues</td><td>200,000</td><td>180,000</td></tr>
    </table></body></html>"""


Q3_RELEASE = _release_html("CONDENSED CONSOLIDATED STATEMENTS OF COMPREHENSIVE INCOME", "October 31, 2026",
                           "792,199", "161,237", "953,436")
SUB = {"kind": "table", "anchor": "CONSOLIDATED\\ STATEMENTS\\ OF\\ COMPREHENSIVE\\ INCOME", "row": "Subscription", "scale": 1000}
PS = {**SUB, "row": "Professional\\ services\\ and\\ other"}
TOTAL = {**SUB, "row": "Total\\ revenues"}
REPORT_TOTAL = {"kind": "xbrl", "concepts": ["Revenues"], "members": {}}


def _sources(release_total: bool) -> dict:
    return {
        "lines": {
            "type.t_sub": {"release": SUB, "report": {"kind": "xbrl", "concepts": ["Revenues"],
                                                      "members": {"ProductOrServiceAxis": "SubscriptionMember"}}},
            "type.t_ps": {"release": PS, "report": {"kind": "xbrl", "concepts": ["Revenues"],
                                                    "members": {"ProductOrServiceAxis": "ServiceMember"}}},
            "kpi_operating.customers": {"hand": "the customer count is a sentence in the 10-K"},
        },
        "groups": {"type": {"report_total": REPORT_TOTAL, **({"release_total": TOTAL} if release_total else {})},
                   "kpi_operating": {"fy_rows": False}},
    }


LABELS = {"t_sub": "Subscription Services", "t_ps": "Professional Services and Other", "customers": "Customers"}


def _row(group, kpi, year, period, end, value, **extra):
    return {"symbol": "VEEV", "group_key": group, "kpi_key": kpi, "fiscal_year": year, "fiscal_period": period,
            "period_end": end, "group_label": "Revenue by Type" if group == "type" else "Operating Metrics",
            "group_kind": "revenue_breakdown" if group == "type" else "metric", "group_order": 0, "kpi_label": LABELS[kpi],
            "kpi_order": 0, "unit": "currency" if group == "type" else "count", "currency": "USD", "value": value,
            "method": "xbrl", "validation_status": "verified", "owner_decision": "confirmed",
            "source_accession": f"acc-{year}{period}", "source_url": "https://www.sec.gov/a.htm", **extra}


def _stored() -> list[dict]:
    rows = []
    for year, period, end, sub, ps in (("2027", "Q1", "2026-04-30", 730175e3, 152773e3),
                                       ("2027", "Q2", "2026-07-31", 766764e3, 161199e3)):
        total = {"locator": {"total": sub + ps}}
        rows += [_row("type", "t_sub", year, period, end, sub, **total), _row("type", "t_ps", year, period, end, ps, **total)]
    # Customers: stored at each fiscal year end only (Q4, from the 10-K).
    rows += [_row("kpi_operating", "customers", "2026", "Q4", "2026-01-31", 1500.0, method="ai")]
    return rows


RELEASE = FilingRef("acc-rel-q3", "8-K", date(2026, 12, 3), "earnings_release", "https://www.sec.gov/rel.htm",
                    period_end=date(2026, 10, 31))
REPORT = FilingRef("acc-10q-q3", "10-Q", date(2026, 12, 4), "periodic_report", "https://www.sec.gov/q.htm",
                   period_end=date(2026, 10, 31))


def _q3_facts():
    def fact(value, member=None):
        return {"concept": "us-gaap:Revenues", "numeric_value": value, "period_type": "duration",
                "period_start": "2026-08-01", "period_end": "2026-10-31", PROD: member}
    return facts_of(pd.DataFrame([fact(953436e3), fact(792199e3, "veev:SubscriptionMember"),
                                  fact(161237e3, "veev:ServiceMember")]))


def _refresh(values, release_total=True, filings=None):
    document = parse_document(Q3_RELEASE, RELEASE.source_url)
    spec = {"model": "owner", "version": 1, "sources": _sources(release_total)}
    return OwnerRefresh("VEEV", spec, values, filings or {},
                        facts=lambda ref: _q3_facts() if ref.accession == REPORT.accession else None,
                        document=lambda ref: document if ref.accession == RELEASE.accession else None)


# --- G1: a breakdown with release sources and no release total --------------------------------------------------------

def test_group_problems_names_a_breakdown_side_with_no_total():
    with_total, _ = parse_sources(_sources(True))
    without, _ = parse_sources(_sources(False))
    assert group_problems(with_total, {"type"}) == []
    problems = group_problems(without, {"type"})
    assert [(group, side) for group, side, _ in problems] == [("type", "release")]
    assert "no release total" in problems[0][2]
    # A metric group (not a breakdown) stands on its own cells: no problem.
    assert group_problems(without, set()) == []
    # Report sources with no report total are a problem too.
    no_report = _sources(True)
    del no_report["groups"]["type"]["report_total"]
    assert [(g, s) for g, s, _ in group_problems(parse_sources(no_report)[0], {"type"})] == [("type", "report")]


def test_a_release_tied_to_its_total_row_stands_verified():
    plan = _refresh(_stored()).plan([], [RELEASE])
    rows = {r["kpi_key"]: r for r in plan.rows}
    assert set(rows) == {"t_sub", "t_ps"}
    assert all(r["validation_status"] == "verified" and r["locator"]["total"] == 953436e3 for r in rows.values())
    assert rows["t_sub"]["value"] == 792199e3


def test_without_a_release_total_the_release_rows_are_held():
    plan = _refresh(_stored(), release_total=False).plan([], [RELEASE])
    rows = {r["kpi_key"]: r for r in plan.rows}
    assert set(rows) == {"t_sub", "t_ps"}
    assert all(r["validation_status"] == "needs_review" for r in rows.values())
    assert any("no total is mapped" in note for note in rows["t_sub"]["notes"])


def test_the_report_replaces_held_release_rows():
    first = _refresh(_stored(), release_total=False).plan([], [RELEASE])
    held = [dict(r, owner_decision=None) for r in first.rows]
    filings = {RELEASE.accession: {"accession": RELEASE.accession, "status": "needs_review",
                                   "document_role": "earnings_release"}}
    second = _refresh(_stored() + held, release_total=False, filings=filings).plan([REPORT], [RELEASE])
    rows = {r["kpi_key"]: r for r in second.rows if r["fiscal_period"] == "Q3"}
    assert set(rows) == {"t_sub", "t_ps"}
    assert all(r["validation_status"] == "verified" and r["source_accession"] == REPORT.accession
               and r["locator"]["total"] == 953436e3 for r in rows.values())


def test_a_total_is_proven_on_every_release_though_one_titles_its_table_differently():
    # VEEV's Q4 release says "CONSOLIDATED STATEMENTS ...", its others "CONDENSED CONSOLIDATED STATEMENTS ...": the anchor
    # all share is the total's source, where the newest release's own would fail the Q4 one.
    filings = [("CONDENSED CONSOLIDATED STATEMENTS OF COMPREHENSIVE INCOME", "2027", "Q2", "July 31, 2026", 927963e3),
               ("CONDENSED CONSOLIDATED STATEMENTS OF COMPREHENSIVE INCOME", "2027", "Q1", "April 30, 2026", 882948e3),
               ("CONSOLIDATED STATEMENTS OF COMPREHENSIVE INCOME", "2026", "Q4", "January 31, 2026", 835951e3)]
    pairs = []
    for caption, year, period, end, total in filings:
        document = parse_document(_release_html(caption, end, f"{total / 1e3 - 100_000:,.0f}", "100,000",
                                                f"{total / 1e3:,.0f}"), "https://www.sec.gov/r.htm")
        day = pd.Timestamp(end).date()
        document.set_period(day)
        row = {"group_key": "type", "kpi_key": "t_sub", "fiscal_year": year, "fiscal_period": period,
               "period_end": day.isoformat(), "value": total - 100e6, "group_kind": "revenue_breakdown", "unit": "currency"}
        pairs.append((Evidence(row, None, None, document), total))
    source = derive_total("type", {}, pairs, {}, "release", None)
    assert isinstance(source, TableSource) and source.row == "Total\\ revenues" and source.scale == 1000
    assert source.anchor == "CONSOLIDATED\\ STATEMENTS\\ OF\\ COMPREHENSIVE\\ INCOME"


# --- G2: a table-read figure says it was read by code --------------------------------------------------------------------

def test_a_release_table_read_carries_a_code_reader_key_row_label_and_quote():
    row = next(r for r in _refresh(_stored()).plan([], [RELEASE]).rows if r["kpi_key"] == "t_sub")
    locator = row["locator"]
    assert locator["release_table"] == "CONSOLIDATED STATEMENTS OF COMPREHENSIVE INCOME"
    assert "quarter_table" not in locator
    assert locator["row_label"] == "Subscription"
    assert locator["quote"].startswith("Subscription") and "792,199" in locator["quote"]
    # An XBRL read keeps its own shape: no table key.
    report_rows = _refresh(_stored()).plan([REPORT], []).rows
    assert report_rows and all("release_table" not in r["locator"] and "quarter_table" not in r["locator"]
                               for r in report_rows)


# --- G3: a line the owner stores at year end only -----------------------------------------------------------------------

def test_a_year_end_only_line_is_asked_for_in_a_fourth_quarter_only():
    refresh = _refresh(_stored())
    assert refresh.year_end_only(refresh.lines()["kpi_operating.customers"])
    q3 = refresh.plan([], [RELEASE])
    assert not [h for h in q3.hand if h.kpi_key == "customers"]
    # Its fourth quarter: the 10-K's year end (FY2027, January 31, 2027) queues it.
    stored = _stored() + [_row("type", k, "2027", "Q3", "2026-10-31", v, locator={"total": 953436e3})
                          for k, v in (("t_sub", 792199e3), ("t_ps", 161237e3))]
    q4_release = FilingRef("acc-rel-q4", "8-K", date(2027, 3, 4), "earnings_release", "https://www.sec.gov/r4.htm",
                           period_end=date(2027, 1, 31))
    q4 = _refresh(stored).plan([], [q4_release])
    assert [(h.kpi_key, h.kind, h.fiscal_period) for h in q4.hand if h.kpi_key == "customers"] == [("customers", "hand", "Q4")]


def test_a_mapped_year_end_only_line_is_not_reported_missing_in_other_quarters():
    """EMCOR's headcount is a mapped sentence of its 10-K: no other quarter's filing has it, and none is asked for it."""
    refresh = _refresh(_stored())
    sources = refresh.sources.model_dump(mode="json", exclude_none=True)
    sources["lines"]["kpi_operating.customers"] = {"balance": True, "release": {
        "kind": "table", "anchor": "Customer Count", "row": "Customers", "unit": "count", "instant": True}}
    mapped = OwnerRefresh("VEEV", {"model": "owner", "version": 1, "sources": sources}, _stored(), {},
                          facts=refresh._facts, document=refresh._document)
    assert not [h for h in mapped.plan([], [RELEASE]).hand if h.kpi_key == "customers"]


def test_a_line_that_moved_to_the_ten_k_alone_is_read_at_year_end_only():
    """OKTA's customer count: in every 10-Q until fiscal 2025, since then in the 10-K alone."""
    moved = _stored() + [_row("kpi_operating", "customers", year, period, end, value) for year, period, end, value in (
        ("2025", "Q2", "2024-07-31", 1300.0), ("2025", "Q3", "2024-10-31", 1350.0), ("2025", "Q4", "2025-01-31", 1400.0))]
    refresh = _refresh(moved)
    assert refresh.year_end_only(refresh.lines()["kpi_operating.customers"])
    assert not [h for h in refresh.plan([], [RELEASE]).hand if h.kpi_key == "customers"]
    q3 = moved + [_row("type", k, "2027", "Q3", "2026-10-31", v, locator={"total": 953436e3})
                  for k, v in (("t_sub", 792199e3), ("t_ps", 161237e3))]
    assert "kpi_operating.customers" in _refresh(q3).current_lines("quarter", year_end=True)
    # A line stored every quarter is not one, though its newest figure is a fourth quarter's.
    quarterly = [row for row in moved if (row["fiscal_year"], row["fiscal_period"]) != ("2026", "Q4")]
    refresh = _refresh(quarterly)
    assert not refresh.year_end_only(refresh.lines()["kpi_operating.customers"])
