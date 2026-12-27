"""Cells and rows Loews' and IDEX's filings print: a blank cell in a column that is there, a metric blank for two quarters
but printed for its year, a rollforward whose two totals differ by their date, a table dated by its sentence alone, and an
elimination of nothing."""
from datetime import date

import pandas as pd
import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import NONE, ONE, facts_of, resolve_table
from kpi_extractor.owner.sources import TableSource
from tests.owner.test_owner_refresh import SOURCES, _fact, _owner_row, _refresh, _report

URL = "https://www.sec.gov/x.htm"
CNA = "The following tables summarize the results of CNA's Property & Casualty operations for the three and six months ended June 30, 2026"


def _cna(caption, rate):
    return [[caption, "Specialty", "Commercial", "International", "Total"], ["(In millions, except %)", "", "", "", ""],
            ["Net written premiums", "$937", "$1,643", "$385", "$2,965"], ["Rate", *rate],
            ["Retention", "85", "81", "87", "83"]]


LOEWS = Document(URL, tables={"T1": Table("T1", CNA, _cna("Three Months Ended June 30, 2026", ["4%", "", "(5)%", ""])),
                              "T2": Table("T2", CNA, _cna("Six Months Ended June 30, 2026", ["4%", "1%", "(5)%", "1%"]))})


def _rate(column, end=date(2026, 6, 30), duration="quarter"):
    source = TableSource(anchor="results of CNA.s Property", row="Rate", column_header=f"^{column}", unit="percent")
    return resolve_table(LOEWS, source, end, duration)


def test_a_blank_cell_is_the_lines_own_gap_not_a_changed_layout():
    assert _rate("Specialty").value == 4.0
    blank = _rate("Commercial")
    assert blank.status == NONE and not blank.basis and "prints no figure" in blank.reason  # never the six months' 1%
    assert _rate("Commercial", duration="ytd").value == 1.0


def test_a_period_no_table_has_is_still_a_changed_layout():
    assert _rate("Commercial", end=date(2026, 9, 30)).basis


BACKLOG = "Total projected operating revenues under committed firm agreements as of December 31, {}"


def _backlog(end, rows=None):
    rows = rows or [["As of December 31, 2025", ""], ["(In millions)", ""], [BACKLOG.format(2024), "$14,184"], ["Adjustments for:", ""],
                    ["Firm agreements entered into in 2025", "7,011"], [BACKLOG.format(2025), "$19,556"]]
    source = TableSource(anchor="rollforward of projected operating revenues", scale=1e6, instant=True,
                         row=r"Total projected operating revenues under committed firm agreements as of .*")
    table = Table("T1", "The table below shows a rollforward of projected operating revenues (in millions):", rows)
    return resolve_table(Document(URL, tables={"T1": table}), source, end, "fy")


def test_rows_that_differ_by_their_date_give_the_periods_own():
    found = _backlog(date(2025, 12, 31))
    assert (found.status, found.value) == (ONE, 19556e6)


def test_rows_with_other_words_stay_ambiguous():
    rows = [["As of December 31, 2025", ""], [BACKLOG.format(2024), "$14,184"], [BACKLOG.format(2025) + " (gross)", "$19,556"]]
    assert _backlog(date(2025, 12, 31), rows).status not in (ONE, NONE)


SHARES = "The following table illustrates sales to customers within and outside the U.S. as a percentage of total sales "
UNITS = [["", "Domestic", "International"], ["HST", "47%", "53%"], ["Pumps", "58%", "42%"]]


def _share(context=SHARES + "for the year ended December 31, 2025:", rows=UNITS, end=date(2025, 12, 31), duration="fy", header="^Domestic$"):
    source = TableSource(anchor="within and outside the U.S.", row="Pumps", unit="percent", column_header=header)
    return resolve_table(Document(URL, tables={"T1": Table("T1", context, rows)}), source, end, duration)


def test_a_sentence_of_one_year_dates_a_table_without_years():
    assert _share().value == 58.0
    assert _share(header="^International$").value == 42.0


@pytest.mark.parametrize("change", [
    {"end": date(2024, 12, 31)}, {"duration": "quarter"}, {"header": None}, {"header": "tic|nat"},
    {"context": SHARES + "for the years ended December 31, 2025 and 2024:"},                 # which year is each column?
    {"context": SHARES + "for the year ended December 31, 2025. It excludes services."},     # not the table's own sentence
    {"rows": [["", "Domestic", "International"], ["", "Net", "Gross"], *UNITS[1:]]},         # two rows of names
])
def test_an_open_sentence_or_header_gives_nothing(change):
    assert _share(**change).status == NONE


def _zero(total):
    facts = pd.DataFrame([_fact(total, "2026-07-01", "2026-09-30"), _fact(700.0, "2026-07-01", "2026-09-30", seg="fake:AlphaMember"),
                          _fact(0.0, "2026-07-01", "2026-09-30", seg="fake:BetaMember")])
    plan = _refresh(facts=lambda ref: facts_of(facts)).plan([_report()], [])
    return {row["kpi_key"]: (row["value"], row["validation_status"]) for row in plan.rows}


def test_a_zero_the_total_ties_stands():
    assert _zero(700.0) == {"alpha": (700.0, "verified"), "beta": (0.0, "verified")}


def test_a_zero_within_rounding_alone_is_held():
    assert _zero(701.0)["beta"] == (0.0, "needs_review")


def _metric_plan(kind, year_row=True):
    """A metric last given by quarter in Q1 2025, then for the year 2025 alone; the refresh reads Q1 2026."""
    rows = [_owner_row("segments", kpi, "2025", period, end, value) for kpi, value in (("alpha", 600.0), ("beta", 400.0))
            for period, end in (("Q3", "2025-09-30"), ("Q4", "2025-12-31"))]
    rows.append(_owner_row("rates", "gamma", "2025", "Q1", "2025-03-31", 200.0, kind=kind))
    if year_row:
        rows.append(_owner_row("rates", "gamma", "2025", "FY", "2025-12-31", 900.0, kind=kind))
    gamma = {"report": {"kind": "xbrl", "concepts": ["Revenues"], "members": {"StatementBusinessSegmentsAxis": "GammaMember"}}}
    facts = facts_of(pd.DataFrame([_fact(value, "2026-01-01", "2026-03-31", **({"seg": f"fake:{member}Member"} if member else {}))
                                   for member, value in (("", 1200.0), ("Alpha", 700.0), ("Beta", 500.0), ("Gamma", 250.0))]))
    sources = {**SOURCES, "lines": {**SOURCES["lines"], "rates.gamma": gamma},
               "groups": {**SOURCES["groups"], "segments": {**SOURCES["groups"]["segments"], "known_members": ["GammaMember"]}}}
    plan = _refresh(values=rows, sources=sources, facts=lambda ref: facts).plan([_report("acc-2026Q1", date(2026, 3, 31))], [])
    return [row["value"] for row in plan.rows if row["kpi_key"] == "gamma"]


def test_a_metric_blank_for_two_quarters_but_given_for_its_year_is_read_again():
    assert _metric_plan("metric") == [250.0]


def test_a_stopped_metric_and_a_breakdowns_line_stay_history():
    assert _metric_plan("metric", year_row=False) == []
    assert _metric_plan("revenue_breakdown") == []
