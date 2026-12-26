"""Year-end figures in the owner-locked refresh (owner/year_rows.py): the fourth quarter's row is the year's too where the
owner stores it so, and an annual report's table headed by years alone serves it. The table is Edison International's
customers by class (10-K for 2025); LyondellBasell's release heads its dates with "Millions of U.S. dollars"."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.owner.resolve import NONE, ONE, resolve_table
from kpi_extractor.owner.sources import TableSource
from kpi_extractor.sources.base import FilingRef

CUSTOMERS = [["(in thousands)", "2025", "2024", "2023"], ["Residential", "4,700", "4,680", "4,650"], ["Total", "5,389", "5,360", "5,330"]]
TITLE = "SCE's total number of customers by class were as follows:"
SOURCE = {"kind": "table", "anchor": "total number of customers by class were as follows", "scale": 1000.0, "unit": "count"}
SOURCES = {"lines": {f"kpi_operating.{kpi}": {"report": {**SOURCE, "row": row}, "balance": True, "named": "the row is the line"}
                     for kpi, row in (("residential", "Residential"), ("total", "Total"))}, "groups": {}}
VALUES = {("residential", "2023"): 4650e3, ("residential", "2024"): 4680e3, ("total", "2023"): 5330e3, ("total", "2024"): 5360e3}


def _row(kpi, year, period, end, value, **extra):
    return {"symbol": "FAKE", "group_key": "kpi_operating", "kpi_key": kpi, "fiscal_year": year, "fiscal_period": period,
            "period_end": end, "group_label": "Operating Metrics", "group_kind": "metric", "group_order": 0,
            "kpi_label": f"{kpi.title()} customers", "kpi_order": 0, "unit": "count", "currency": None, "value": value,
            "method": "ai", "validation_status": "verified", "owner_decision": "confirmed", "source_accession": "acc-old",
            "source_url": "https://www.sec.gov/a.htm", "locator": {}, **extra}


def _stored(years=True):
    rows = [_row(kpi, year, "Q4", f"{year}-12-31", value) for (kpi, year), value in VALUES.items()]
    if years:
        rows += [_row(kpi, year, "FY", f"{year}-12-31", value) for (kpi, year), value in VALUES.items()]
    # A quarterly metric, so that the first quarter's 10-Q is the next period.
    ends = {"Q1": "2025-03-31", "Q2": "2025-06-30", "Q3": "2025-09-30"}
    return rows + [_row("orders", "2025", period, end, 10.0) for period, end in ends.items()]


def _ref(form="10-K", end=date(2025, 12, 31)):
    return FilingRef(f"acc-{form}-{end}", form, date(end.year + (end.month == 12), 2 if end.month == 12 else end.month + 1, 20),
                     "periodic_report", "https://www.sec.gov/k.htm", period_end=end)


def _plan(values, ref=None, rows=CUSTOMERS, sources=SOURCES, rejected=frozenset()):
    document = Document("https://www.sec.gov/k.htm", tables={"T0": Table("T0", TITLE, rows)} if rows else {})
    return OwnerRefresh("FAKE", {"model": "owner", "version": 1, "sources": sources}, values, {}, facts=lambda ref: [],
                        document=lambda ref: document, rejected=rejected).plan([ref or _ref()], [])


def _written(plan):
    return {(row["kpi_key"], row["fiscal_year"], row["fiscal_period"]): row["value"] for row in plan.rows}


def _about(plan, *kpis):
    return [entry for entry in plan.hand if entry.kpi_key in kpis or not entry.kpi_key]


def test_a_table_headed_by_years_gives_the_year_end_quarter_and_the_year():
    plan = _plan(_stored())
    assert _written(plan) == {("residential", "2025", "Q4"): 4700e3, ("residential", "2025", "FY"): 4700e3,
                              ("total", "2025", "Q4"): 5389e3, ("total", "2025", "FY"): 5389e3}
    year = next(row for row in plan.rows if row["fiscal_period"] == "FY")
    assert year["validation_status"] == "verified" and year["period_end"] == "2025-12-31" and "owner_decision" not in year
    assert year["locator"]["header"].startswith("2025") and "year-end figure" in year["notes"][-1]
    assert not _about(plan, "residential", "total")


def test_a_line_the_owner_stores_without_years_gets_none():
    assert {period for _, _, period in _written(_plan(_stored(years=False)))} == {"Q4"}


def test_a_year_that_is_not_the_year_end_figure_is_never_copied():
    values = [{**row, "value": row["value"] - 5e3} if row["fiscal_period"] == "FY" else row for row in _stored()]
    assert {period for _, _, period in _written(_plan(values))} == {"Q4"}


def test_one_year_equal_by_chance_is_no_proof():
    values = [{**row, "value": row["value"] - 5e3} if (row["fiscal_period"], row["fiscal_year"]) == ("FY", "2023") else row
              for row in _stored()]
    assert {period for _, _, period in _written(_plan(values))} == {"Q4"}


def test_years_that_stopped_long_ago_are_not_resumed():
    values = [row for row in _stored() if not (row["fiscal_period"] == "FY" and row["fiscal_year"] == "2024")]
    values = [{**row, "fiscal_year": "2020", "period_end": "2020-12-31"} if row["fiscal_year"] == "2023" else row for row in values]
    assert {period for _, _, period in _written(_plan(values))} == {"Q4"}


def test_a_stored_fourth_quarter_gives_the_year_without_being_written_again():
    values = _stored() + [_row("total", "2025", "Q4", "2025-12-31", 5389e3, owner_decision=None)]
    written = _written(_plan(values))
    assert written[("total", "2025", "FY")] == 5389e3 and ("total", "2025", "Q4") not in written


def test_a_year_is_not_written_where_the_stored_quarter_and_the_filing_differ():
    values = _stored() + [_row("total", "2025", "Q4", "2025-12-31", 5000e3)]
    plan = _plan(values)
    assert ("total", "2025", "FY") not in _written(plan) and [entry.kind for entry in _about(plan, "total")] == ["differs"]


def test_a_year_the_owner_rejected_or_already_stores_is_left():
    rejected = {("kpi_operating", "total", "2025", "FY")}
    assert ("total", "2025", "FY") not in _written(_plan(_stored(), rejected=rejected))
    values = _stored() + [_row("total", "2025", "FY", "2025-12-31", 5389e3)]
    assert ("total", "2025", "FY") not in _written(_plan(values))


def test_a_10q_without_the_year_end_table_does_not_hold_the_other_metrics():
    values = _stored() + [_row(kpi, "2025", "Q4", "2025-12-31", value) for kpi, value in (("residential", 4700e3), ("total", 5389e3))]
    values.append(_row("orders", "2025", "Q4", "2025-12-31", 10.0))
    orders = {"report": {"kind": "table", "anchor": "Orders", "row": "Orders", "scale": 1.0, "unit": "count", "column": 1}}
    sources = {**SOURCES, "lines": {**SOURCES["lines"], "kpi_operating.orders": orders}}
    plan = OwnerRefresh("FAKE", {"model": "owner", "version": 1, "sources": sources}, values, {}, facts=lambda ref: [],
                        document=lambda ref: Document("https://www.sec.gov/q.htm", tables={"T0": Table("T0", "Orders", [
                            ["", "March 31, 2026"], ["Orders", "12"]])})).plan([_ref("10-Q", date(2026, 3, 31))], [])
    assert _written(plan) == {("orders", "2026", "Q1"): 12.0} and not plan.hand


def test_a_part_of_the_year_under_a_bare_year_is_no_year_end():
    table = Table("T0", f"{TITLE} three months", CUSTOMERS, period_end=date(2025, 12, 31), annual=True)
    source = TableSource(**{**SOURCE, "anchor": "customers by class", "row": "Total", "instant": True})
    found = resolve_table(Document("https://www.sec.gov/k.htm", tables={"T0": table}), source, date(2025, 12, 31), "fy", label=("2025", "FY"))
    assert found.status == NONE


# LyondellBasell, 8-K 0001489393-26-000067 (Q3 2026), Table 6.
LYB = [
    ["", "", "Three Months Ended", "", "Nine Months Ended", "", ""],
    ["Millions of U.S. dollars", "", "September 30, 2026", "June 30, 2026", "September 30, 2026", "", "September 30, 2025"],
    ["EBITDA:", "", "", "", "", "", ""],
    ["Olefins & Polyolefins - Americas", "", "$641", "$1,183", "$2,151", "", "$982"],
    ["Olefins & Polyolefins - EAI", "", "26", "(432)", "(441)", "", "(362)"],
]


@pytest.mark.parametrize("label", ["Millions of U.S. dollars", "In millions of dollars", "Millions of US dollars"])
def test_a_scale_in_words_beside_dates_heads_the_columns(label):
    rows = [LYB[0], [label, *LYB[1][1:]], *LYB[2:]]
    document = Document("https://www.sec.gov/x.htm", tables={"T0": Table("T0", "Reconciliation of EBITDA by Segment", rows)})
    read = lambda row, end, span: resolve_table(document, TableSource(anchor="EBITDA by Segment", section="EBITDA", row=row, scale=1e6), end, span)  # noqa: E731
    assert (read("Olefins & Polyolefins - Americas", date(2026, 9, 30), "quarter").status) == ONE
    assert read("Olefins & Polyolefins - Americas", date(2026, 9, 30), "quarter").value == pytest.approx(641e6)
    assert read("Olefins & Polyolefins - EAI", date(2026, 6, 30), "quarter").value == pytest.approx(-432e6)
