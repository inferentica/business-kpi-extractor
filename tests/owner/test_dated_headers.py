"""Header rows the owner readers took for data, and headers they could not date (owner/resolve.py). Rows are copied from
the real filings: Con Edison's 10-Q MD&A sales tables and 10-K segment note (2026-11-05, 2026-02), Live Nation's Q3 2026
release, Entergy's Q3 2026 release."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import (NONE, ONE, _SCALE_LABEL, _columns, _first_data_row, resolve_table)
from kpi_extractor.owner.sources import TableSource

CAPTION = "CECONY’s electric sales and deliveries for the three months ended September 30, 2026 compared with the 2025 period were:"

# Con Edison 10-Q, table T72 (columns after Variation left out).
CE_SALES = Table("T72", CAPTION, [
    ["", "", "Millions of kWh Delivered", "", "", "", "", "", "", "Revenues in Millions (a)", "", ""],
    ["", "", "For the Three Months Ended", "", "", "", "", "", "", "For the Three Months Ended", "", ""],
    ["Description", "", "September 30, 2026", "", "September 30, 2025", "", "Variation", "PercentVariation", "",
     "September 30, 2026", "September 30, 2025", "Variation"],
    ["Residential/Religious (b)", "", "4,563", "", "4,158", "", "405", "9.7%", "", "$1,806", "$1,514", "$292"],
    ["Commercial/Industrial", "", "3,070", "", "3,035", "", "35", "1.2", "", "1,024", "964", "60"],
])
# Con Edison 10-Q, table T74 (no blank cells between the dates).
CE_GAS = Table("T74", "CECONY’s gas sales and deliveries, excluding off-system sales, for the three months ended September 30, 2026:", [
    ["", "Thousands of Dt Delivered", "", "", "", "", "Revenues in Millions (a)", "", "", ""],
    ["", "For the Three Months Ended", "", "", "", "", "For the Three Months Ended", "", "", ""],
    ["Description", "September 30, 2026", "September 30, 2025", "Variation", "PercentVariation", "",
     "September 30, 2026", "September 30, 2025", "Variation", "PercentVariation"],
    ["Residential", "4,198", "3,896", "302", "7.8%", "", "$156", "$157", "$(1)", "(0.6)%"],
])
# Con Edison 10-Q, table T70: the date row is followed by a row naming each column, its years among the words.
CE_SEGMENTS = Table("T70", "CECONY", [
    ["", "For the Three Months Ended September 30, 2026", "", "", "", "For the Three Months Ended September 30, 2025", "", "", "", ""],
    ["(Millions of Dollars)", "Electric", "Gas", "Steam", "2026 Total", "Electric", "Gas", "Steam", "2025 Total", "2026-2025 Variation"],
    ["Operating revenues", "$4,073", "$412", "$62", "$4,547", "$3,733", "$392", "$56", "$4,181", "$366"],
])
# Con Edison 10-K segment note: the whole header is the label cell.
CE_NOTE = Table("T313", "The financial data for the business segments are as follows:", [
    ["As of and for the Year Ended December 31, 2025(Millions of Dollars)", "Operatingrevenues", "Inter-segment revenues", "Operatingincome"],
    ["CECONY", "", "", ""],
    ["Electric", "$11,670", "$20", "$2,056"],
    ["Gas", "3,278", "9", "751"],
])
# A table printing a 3-month and a 9-month column under one caption.
BOTH = Table("T", "Selected results", [
    ["", "For the Three Months Ended", "", "For the Nine Months Ended", ""],
    ["Description", "September 30, 2026", "September 30, 2025", "September 30, 2026", "September 30, 2025"],
    ["Revenues", "1,610", "1,543", "4,914", "4,516"],
])
# Live Nation Q3 2026 release: a scale label over a date row with no space after the comma.
LYV_BALANCE = Table("A_T5", "Reconciliation of Free Cash to Cash and Cash Equivalents", [
    ["($ in millions)", "September 30,2026", "September 30,2025"],
    ["Cash and cash equivalents", "$8,257.5", "$6,750.5"],
    ["Short-term investments", "69.1", "67.6"],
])
# Entergy Q3 2026 release: years under "Third quarter" and "Year-to-date", under a title naming both.
ETR_EARNINGS = Table("A_T3", "Appendix A-1: Consolidated earnings - reconciliation of GAAP to non-GAAP measures", [
    ["", "Appendix A-1: Consolidated earnings Third quarter and year-to-date 2026 vs. 2025", "", "", "", "", ""],
    ["", "Third quarter", "", "", "Year-to-date", "", ""],
    ["", "2026", "2025", "Change", "2026", "2025", "Change"],
    ["(After-tax, $ in millions)", "", "", "", "", "", ""],
    ["Utility", "1,079", "810", "269", "2,245", "1,899", "346"],
    ["Consolidated", "940", "694", "247", "1,808", "1,522", "285"],
])


def _doc(table: Table, period: date | None = None) -> Document:
    document = Document(source_url="https://www.sec.gov/x", tables={table.id: table}, order=[table.id])
    document.set_period(period)
    return document


def _dated(table):
    return {col: (days, span) for col, (days, span, _) in _columns(table).items() if days}


# --- bug 1: date-header rows ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("table, first", [(CE_SALES, 3), (CE_GAS, 3), (CE_SEGMENTS, 2), (BOTH, 2), (LYV_BALANCE, 1)])
def test_a_row_of_dates_under_a_label_is_a_header_not_the_first_figures(table, first):
    assert _first_data_row(table) == first


def test_con_edison_sales_columns_get_their_own_dates():
    assert _dated(CE_SALES) == {2: ([date(2026, 9, 30)], "quarter"), 4: ([date(2025, 9, 30)], "quarter"),
                                9: ([date(2026, 9, 30)], "quarter"), 10: ([date(2025, 9, 30)], "quarter")}
    assert _dated(CE_GAS) == {1: ([date(2026, 9, 30)], "quarter"), 2: ([date(2025, 9, 30)], "quarter"),
                              6: ([date(2026, 9, 30)], "quarter"), 7: ([date(2025, 9, 30)], "quarter")}


def test_the_revenue_and_kwh_columns_are_told_apart_by_their_header():
    revenue = TableSource(anchor="electric sales and deliveries", row="Residential/Religious", column_header="Revenues in Millions", scale=1e6)
    kwh = TableSource(anchor="electric sales and deliveries", row="Residential/Religious", column_header="kWh Delivered", scale=1e6, unit="count")
    document = _doc(CE_SALES)
    assert resolve_table(document, revenue, date(2026, 9, 30), "quarter").value == 1806e6
    assert resolve_table(document, revenue, date(2025, 9, 30), "quarter").value == 1514e6
    assert resolve_table(document, kwh, date(2026, 9, 30), "quarter").value == 4563e6
    # The variation columns have no date: no other quarter finds a column.
    assert resolve_table(document, revenue, date(2026, 6, 30), "quarter").status == NONE


def test_the_nine_month_column_is_never_read_for_the_quarter():
    source = TableSource(anchor="Selected results", row="Revenues", scale=1)
    document = _doc(BOTH)
    assert _dated(BOTH) == {1: ([date(2026, 9, 30)], "quarter"), 2: ([date(2025, 9, 30)], "quarter"),
                            3: ([date(2026, 9, 30)], "ytd"), 4: ([date(2025, 9, 30)], "ytd")}
    got = {(end, duration): resolve_table(document, source, end, duration).value
           for end in (date(2026, 9, 30), date(2025, 9, 30)) for duration in ("quarter", "ytd")}
    assert got == {(date(2026, 9, 30), "quarter"): 1610, (date(2025, 9, 30), "quarter"): 1543,
                   (date(2026, 9, 30), "ytd"): 4914, (date(2025, 9, 30), "ytd"): 4516}
    assert resolve_table(document, source, date(2026, 9, 30), "fy").status == NONE


def test_a_row_naming_each_column_with_its_year_is_a_header_row():
    dated = _dated(CE_SEGMENTS)
    assert [dated[col][0] for col in (1, 2, 3, 4)] == [[date(2026, 9, 30)]] * 4
    assert [dated[col][0] for col in (5, 6, 7, 8)] == [[date(2025, 9, 30)]] * 4
    source = TableSource(anchor="CECONY", row="Operating revenues", column_header=r"^.*Electric", scale=1e6)
    assert resolve_table(_doc(CE_SEGMENTS), source, date(2026, 9, 30), "quarter").value == 4073e6


def test_the_ten_k_note_with_its_header_fused_into_the_label_gets_the_year_end():
    assert all(days == [date(2025, 12, 31)] and span == "fy" for days, span, _ in _columns(CE_NOTE).values())
    source = TableSource(anchor="business segments", row="Electric", column_header="Operatingrevenues", scale=1e6)
    got = resolve_table(_doc(CE_NOTE), source, date(2025, 12, 31), "fy")
    assert (got.status, got.value) == (ONE, 11670e6)
    assert resolve_table(_doc(CE_NOTE), source, date(2024, 12, 31), "fy").status == NONE


def test_a_real_data_row_of_dates_is_still_data():
    # "Maturity date" names no scale and no header: its dates are figures of the table.
    assert _first_data_row(Table("T", "", [["Maturity date", "June 1, 2030", "June 1, 2031"], ["Net revenues", "1", "2"]])) == 0
    # A figure beside the date makes the row one of figures.
    assert _first_data_row(Table("T", "", [["Description", "June 1, 2030", "1,200"], ["Net revenues", "1", "2"]])) == 0


# --- bug 2: release headers ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("label", ["($ in millions)", "($ millions)", "(in millions)", "(US$ in thousands)", "(in $ millions)",
                                   "(dollars in millions)", "(Millions of Dollars)", "(€ in millions)"])
def test_scale_labels(label):
    assert _SCALE_LABEL.fullmatch(label)


@pytest.mark.parametrize("label", ["($ in millions, except per share)", "(in millions of kWh)", "Description", "($)"])
def test_other_labels_are_no_scale_label(label):
    assert not _SCALE_LABEL.fullmatch(label)


def test_a_scale_label_over_a_date_row_without_a_space_after_the_comma():
    assert _dated(LYV_BALANCE) == {1: ([date(2026, 9, 30)], None), 2: ([date(2025, 9, 30)], None)}
    source = TableSource(anchor="Free Cash to Cash", row="Cash and cash equivalents", scale=1e6, instant=True)
    got = resolve_table(_doc(LYV_BALANCE), source, date(2026, 9, 30), "quarter")
    assert (got.status, got.value, got.locator["col"]) == (ONE, 8257.5e6, 1)


def test_year_only_headings_take_the_filings_period_of_report():
    assert _dated(ETR_EARNINGS) == {}  # no period of report known: nothing is dated
    document = _doc(ETR_EARNINGS, date(2026, 9, 30))
    dated = _dated(document.tables["A_T3"])
    assert dated == {1: ([date(2026, 9, 30)], "quarter"), 2: ([date(2025, 9, 30)], "quarter"),
                     4: ([date(2026, 9, 30)], "ytd"), 5: ([date(2025, 9, 30)], "ytd")}
    source = TableSource(anchor="Appendix A-1", row="Consolidated", scale=1e6)
    values = {(end, duration): resolve_table(document, source, end, duration).value
              for end in (date(2026, 9, 30), date(2025, 9, 30)) for duration in ("quarter", "ytd")}
    assert values == {(date(2026, 9, 30), "quarter"): 940e6, (date(2025, 9, 30), "quarter"): 694e6,
                      (date(2026, 9, 30), "ytd"): 1808e6, (date(2025, 9, 30), "ytd"): 1522e6}


def test_the_caption_nearest_the_figures_names_the_duration_not_the_tables_title():
    document = _doc(ETR_EARNINGS, date(2026, 9, 30))
    assert [span for _, span, _ in _columns(document.tables["A_T3"]).values()][:6] == \
        ["quarter", "quarter", "quarter", "ytd", "ytd", "ytd"]


def test_years_without_a_duration_caption_stay_undated():
    # A table of years alone (an annual summary in a quarter's report) must not be taken for the quarter's own column.
    table = Table("T", "Selected data", [["", "2026", "2025"], ["Revenue", "10", "9"]])
    table.period_end = date(2026, 9, 30)
    assert _dated(table) == {}


def test_a_leap_day_period_moves_to_the_28th():
    table = Table("T", "", [["", "Three months ended", ""], ["", "2028", "2027"], ["Revenue", "10", "9"]])
    table.period_end = date(2028, 2, 29)
    assert [days for days, _, _ in _columns(table).values()] == [[date(2028, 2, 29)], [date(2027, 2, 28)]]


def test_a_cell_the_owner_reader_found_records_its_printed_text():
    revenue = TableSource(anchor="electric sales and deliveries", row="Residential/Religious", column_header="Revenues in Millions", scale=1e6)
    found = resolve_table(_doc(CE_SALES), revenue, date(2026, 9, 30), "quarter")
    assert found.status == ONE
    assert found.locator["value_text"] == "$1,806" and found.locator["row_label"] == "Residential/Religious"


def test_a_singular_month_period_header_names_its_duration():
    # Flex's 10-Q MD&A (Q2 fiscal 2027): "Three-Month Periods Ended" and "Six-Month Periods Ended", singular "Month".
    from kpi_extractor.owner.resolve import _duration
    assert _duration("Three-Month Periods Ended September 26, 2026") == "quarter"
    assert _duration("Six-Month Periods Ended September 26, 2026") == "ytd"
    assert _duration("Twelve-Month Period Ended March 31, 2026") == "fy"
    assert _duration("Fifty-two-week Period") is None or _duration("Fifty-two-week Period") == "fy"
