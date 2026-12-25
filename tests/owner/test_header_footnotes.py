"""Text column headers carrying footnote markers ("Multi-asset(2)", "Alternatives(3)", "% Change(1)", "Change(1)")
or duration-with-date captions ("Nine months ended 9/30/2026") must not terminate table header detection prematurely,
while real negative numbers ("(2)", "(10.5)", "US$(2)", "(2) million") remain data rows."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import ONE, _dated_header_row, _first_data_row, _strip_text_footnote, _years_row, resolve_table
from kpi_extractor.owner.sources import TableSource

ROLLFORWARD_ROWS = [
    ["", "Three months ended 9/30/2026", "", "", "", ""],
    ["(in billions)", "Equity", "Fixed income, including money market", "Multi-asset(2)", "Alternatives(3)", "Total"],
    ["Assets under management at beginning of period", "$919.4", "$222.3", "$690.0", "$61.7", "$1,893.4"],
    ["Net cash flows prior to manager-driven distributions", "(25.6)", "3.4", "(7.6)", "2.7", "(27.1)"],
    ["Manager-driven distributions", "—", "—", "—", "(1.2)", "(1.2)"],
    ["Assets under management at end of period", "$905.1", "$227.5", "$692.8", "$63.5", "$1,888.9"],
]

NET_REVENUE_ROWS = [
    ["", "Three months ended", "", "Q3 2026 vs. Q3 2025", "", "Nine months ended", "", "YTD 2026 vs. YTD 2025", ""],
    ["(in millions)", "9/30/2026", "9/30/2025", "$ Change", "% Change(1)", "9/30/2026", "9/30/2025", "$ Change", "% Change(1)"],
    ["Investment advisory fees", "", "", "", "", "", "", "", ""],
    ["Equity", "$1,047.4", "$1,011.8", "$35.6", "3.5%", "$3,034.0", "$2,894.6", "$139.4", "4.8%"],
    ["Fixed income, including money market", "118.7", "110.1", "8.6", "7.8%", "344.0", "319.2", "24.8", "7.8%"],
    ["Distribution and servicing fees", "34.2", "31.5", "2.7", "8.6%", "99.1", "92.0", "7.1", "7.7%"],
    ["Administrative and other fees", "107.1", "101.0", "6.1", "6.0%", "315.4", "298.5", "16.9", "5.7%"],
]


def _doc(table: Table, period: date = date(2026, 9, 30)) -> Document:
    document = Document("https://www.sec.gov/example.htm", tables={table.id: table}, order=[table.id])
    document.set_period(period)
    return document


@pytest.mark.parametrize("raw, expected", [
    ("Multi-asset(2)", "Multi-asset"),
    ("Alternatives(3)", "Alternatives"),
    ("% Change(1)", "% Change"),
    ("% Change (1)", "% Change"),
    ("Change(1)", "Change"),
    ("$ Change(1)", "$ Change"),
    ("Total (a)", "Total"),
    ("(2)", "(2)"),
    ("$(2)", "$(2)"),
    ("US$(2)", "US$(2)"),
    ("€(10)", "€(10)"),
    ("(10.5)", "(10.5)"),
    ("(2)%", "(2)%"),
    ("(2) million", "(2) million"),
    ("123(1)", "123(1)"),
    ("1,234 (a)", "1,234 (a)"),
    ("As reported 2,484.3", "As reported 2,484.3"),
])
def test_strip_text_footnote_preserves_figures(raw, expected):
    assert _strip_text_footnote(raw) == expected


@pytest.mark.parametrize("row", [
    ["(in billions)", "Equity", "Fixed income", "Multi-asset(2)", "Alternatives(3)", "Total"],
    ["(in millions)", "9/30/2026", "9/30/2025", "$ Change", "% Change(1)", "9/30/2026", "9/30/2025", "$ Change", "% Change (1)"],
    ["(in millions)", "2026", "2025", "% Change(1)", "Change(1)"],
    ["(in billions)", "Three months ended 9/30/2026", "Nine months ended 9/30/2026"],
    ["(Unaudited)", "Nine months ended 9/30/2026", "% Change(1)"],
    ["Description", "As of May 31, 2026", "% Change(1)"],
])
def test_header_rows_with_footnotes_or_duration_dates_are_skipped(row):
    table = Table("T0", "Sample", [row, ["Net revenues", "100.0", "90.0", "10.0", "11.1%"]])
    assert _first_data_row(table) == 1


@pytest.mark.parametrize("row", [
    ["Other adjustment", "(2)", "(10.5)"],
    ["Other adjustment", "$(2)", "12.0"],
    ["Foreign impact", "US$(2)", "€(5)"],
    ["One-time item", "(2) million", "—"],
    ["Maturity date", "June 1, 2030", "June 1, 2031"],
    ["Maturity date", "Three Month Period Ended December 31, 2025", ""],
    ["Year opened", "2026", "(12)"],
    ["Year opened", "2026", "$5"],
    ["With footnote on figure", "123(1)", "456(2)"],
])
def test_real_numeric_rows_remain_data_rows(row):
    table = Table("T0", "Sample", [row, ["Net revenues", "100.0", "90.0"]])
    assert _first_data_row(table) == 0


def test_dated_header_and_years_row_accept_percent_change_footnotes():
    assert _dated_header_row(["(in millions)", "9/30/2026", "9/30/2025", "$ Change", "% Change(1)"])
    assert _dated_header_row(["(in millions)", "9/30/2026", "9/30/2025", "$ Change", "% Change (1)"])
    assert _dated_header_row(["(in billions)", "Three months ended 9/30/2026", "Nine months ended 9/30/2026", "Multi-asset(2)"])
    assert _years_row(["(in millions, except per-share data)", "2025", "2024", "2023", "$ Change", "% Change (1)"])
    assert _years_row(["$ in millions", "2026", "2025", "Change(1)"])
    assert not _years_row(["Year opened", "2026", "(12)"])
    assert not _dated_header_row(["(in millions)", "9/30/2026", "(2)"])


def test_resolve_table_rollforward_with_footnoted_column_headers():
    table = Table("T1", "The components of the change in AUM, by asset class, are shown in the table below.", ROLLFORWARD_ROWS)
    assert _first_data_row(table) == 2
    doc = _doc(table)
    ending_multi = resolve_table(
        doc,
        TableSource(anchor="components of the change in AUM", row="Assets under management at end of period",
                    column_header="Multi-asset", scale=1e9, instant=True),
        date(2026, 9, 30), "quarter",
    )
    ending_alts = resolve_table(
        doc,
        TableSource(anchor="components of the change in AUM", row="Assets under management at end of period",
                    column_header="Alternatives", scale=1e9, instant=True),
        date(2026, 9, 30), "quarter",
    )
    dist_alts = resolve_table(
        doc,
        TableSource(anchor="components of the change in AUM", row="Manager-driven distributions",
                    column_header="Alternatives", scale=1e9),
        date(2026, 9, 30), "quarter",
    )
    assert (ending_multi.status, ending_multi.value) == (ONE, 692.8e9)
    assert (ending_alts.status, ending_alts.value) == (ONE, 63.5e9)
    assert (dist_alts.status, dist_alts.value) == (ONE, -1.2e9)


def test_resolve_table_net_revenues_with_percent_change_footnote():
    table = Table("T41", "Net Revenues", NET_REVENUE_ROWS)
    assert _first_data_row(table) == 3
    doc = _doc(table)
    dist_q = resolve_table(
        doc,
        TableSource(anchor="Net Revenues", row="Distribution and servicing fees", scale=1e6),
        date(2026, 9, 30), "quarter",
    )
    admin_ytd = resolve_table(
        doc,
        TableSource(anchor="Net Revenues", row="Administrative and other fees", scale=1e6),
        date(2026, 9, 30), "ytd",
    )
    assert (dist_q.status, dist_q.value) == (ONE, 34.2e6)
    assert (admin_ytd.status, admin_ytd.value) == (ONE, 315.4e6)
