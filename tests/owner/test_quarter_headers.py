"""Supplement columns headed by bare quarters over a blank label cell (owner/quarter_headers.py), copied from Citizens
Financial's Q3 2026 and Q4 2025 supplements; and Viatris's second block, doubled footnote marks and "—%" growth cells."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.remainder import less_remainder
from kpi_extractor.owner.resolve import NONE, ONE, resolve_table
from kpi_extractor.owner.sources import TableSource

END, YEAR_END = date(2026, 9, 30), date(2025, 12, 31)
Q3, Q4, YEAR = ("2026", "Q3"), ("2025", "Q4"), ("2025", "FY")
SEGMENT = [["", "QUARTERLY TRENDS", *[""] * 8, "FOR THE NINE MONTHS ENDED SEPTEMBER 30,", "", "", ""],
           ["CONSUMER BANKING", "", "", "", "", "", "3Q26 Change", "", "", "", "", "", "2026 Change", ""],
           ["", "3Q26", "2Q26", "1Q26", "4Q25", "3Q25", "2Q26", "", "3Q25", "", "2026", "2025", "2025", ""],
           ["", "", "", "", "", "", "$/bps", "%", "$/bps", "%", "", "", "$/bps", "%"],
           ["Total revenue", "1,710", "1,662", "1,608", "1,614", "1,573", "48", "3", "137", "9", "4,980", "4,610", "370", "8"],
           ["Efficiency ratio", "59.33", "61.10", "63.90", "60.95", "62.26", "(177) bps", "", "(293) bps", "", "61.42", "62.80",
            "(138) bps", ""]]
FULL_YEAR = [["", "QUARTERLY TRENDS", *[""] * 9, "FULL YEAR", "", "", ""],
             ["", "", "", "", "", "", "4Q25 Change", "", "", "", "", "", "", "2025 Change", ""],
             ["", "4Q25", "3Q25", "2Q25", "1Q25", "4Q24", "3Q25", "", "", "4Q24", "", "2025", "2024", "2024", ""],
             ["", "", "", "", "", "", "$/bps", "%", "", "$/bps", "%", "", "", "$/bps", "%"],
             ["Total revenue", "$2,157", "$2,118", "$2,037", "$1,935", "$1,986", "$39", "2%", "", "$171", "9%", "$8,247", "$7,809",
              "$438", "6%"]]
BALANCES = [["", "QUARTERLY TRENDS", *[""] * 8, "3Q26 Change", *[""] * 5],
            ["", "3Q26", "", "", "2Q26", "", "", "3Q25", "", "", "2Q26", "", "", "3Q25", "", ""],
            ["", *["Average Balance", "Interest", "Rate"] * 5],
            ["Total loans and leases", "147,354", "2,034", "5.45", "146,128", "1,968", "5.36", "140,011", "1,897", "5.35", "1,226",
             "66", "9", "7,343", "137", "10"],
            ["Loans held for sale", "1,436", "22", "5.92", "1,715", "26", "6.04", "2,119", "31", "5.73", "(279)", "(4)", "(12)",
             "(683)", "(9)", "19"]]


def document(rows):
    return Document("https://www.sec.gov/x.htm", tables={"T1": Table("T1", "Supplement", rows)})


def read(rows, row, end=END, duration="quarter", label=Q3, unit="amount", **change):
    source = TableSource(anchor="Supplement", row=row, unit=unit, scale=1e6 if unit == "amount" else 1.0, **change)
    return resolve_table(document(rows), source, end, duration, label=label)


@pytest.mark.parametrize("end, label, value", [(END, Q3, 1710e6), (date(2026, 6, 30), ("2026", "Q2"), 1662e6),
                                               (YEAR_END, Q4, 1614e6), (date(2025, 9, 30), ("2025", "Q3"), 1573e6)])
def test_each_quarter_is_its_own_column_never_the_change_from_it(end, label, value):
    assert read(SEGMENT, "Total revenue", end, label=label).value == value


def test_years_are_read_under_their_caption_beside_the_quarters():
    assert read(SEGMENT, "Total revenue", duration="ytd", label=None).value == 4980e6
    assert read(SEGMENT, "Total revenue", date(2025, 9, 30), "ytd", None).value == 4610e6
    assert read(FULL_YEAR, "Total revenue", YEAR_END, label=Q4).value == 2157e6
    assert read(FULL_YEAR, "Total revenue", YEAR_END, "fy", YEAR).value == 8247e6
    assert read(FULL_YEAR, "Total revenue", date(2024, 12, 31), "fy", ("2024", "FY")).value == 7809e6


def test_a_percent_row_is_read_and_a_percent_beside_an_amount_is_not():
    assert read(SEGMENT, "Efficiency ratio", unit="percent").value == 59.33
    beside = [["", "3Q26", "", "2Q26", ""], ["Cards", "$90", "4%", "$85", "3%"]]
    assert read(beside, "Cards", unit="percent").status != ONE


def test_a_quarter_the_header_does_not_print_reads_nothing():
    assert read(SEGMENT, "Total revenue", date(2024, 9, 30), label=("2024", "Q3")).status == NONE
    assert read(SEGMENT, "Total revenue", label=None).status == NONE
    only_change = [["", "", "", "3Q26 Change"], ["", "3Q26", "3Q25", "2Q26"], ["Total revenue", "1,710", "1,573", "48"]]
    assert read(only_change, "Total revenue", date(2026, 6, 30), label=("2026", "Q2")).status == NONE


def test_a_named_column_of_a_quarter_and_its_remainder_row_are_read():
    column = {"column_header": "Average ?Balance"}
    total = read(BALANCES, "Total loans and leases", **column)
    assert total.value == 147354e6 and read(BALANCES, "Total loans and leases", column_header="Yield").status == NONE
    rows = [TableSource(anchor="Supplement", row="Loans held for sale", scale=1e6, sign=-1, **column)]
    source = TableSource(anchor="Supplement", row="Total loans and leases", scale=1e6, **column)
    # The segments' loans hold those for sale: 80,783 + 65,485 + 2,522.
    assert less_remainder(document(BALANCES), source, total, rows, END, "quarter", label=Q3).value == 148790e6
    assert less_remainder(document(BALANCES), source, total, rows, END, "quarter").status == NONE


NAMES = ["(In millions)", "Developed Markets", "Greater China", "JANZ", "Emerging Markets", "Total Reportable Segments"]
PROFIT = [["", "Three Months Ended September 30, 2025", "", "", "", ""], NAMES,
          ["Segment profit", "$937.2", "$428.5", "$66.3", "$232.7", "$1,664.7"],
          ["", "Nine Months Ended September 30, 2025", "", "", "", ""], NAMES,
          ["Segment profit", "$2,557.7", "$1,203.3", "$216.1", "$707.7", "$4,684.8"]]


def test_a_second_block_keeps_the_column_names_under_its_caption():
    end, column = date(2025, 9, 30), {"column_header": "Total Reportable Segments"}
    assert read(PROFIT, "Segment profit", end, **column).value == 1664.7e6
    assert read(PROFIT, "Segment profit", end, "ytd", **column).value == 4684.8e6


GROWTH = [["", "Three Months Ended", "", "", "", ""], ["", "December 31,", "", "", "", ""],
          ["(Unaudited; in millions, except %s and per share amounts)", "2025", "2024", "Reported Change",
           "Operational Change (1)(2)", "Divestiture-Adjusted Operational Change (1)(2)"],
          ["Developed Markets", "2,247.4", "2,146.1", "5%", "—%", "—%"], ["Generics", "1,344.9", "1,349.5", "—%", "(3)%", "(3)%"],
          ["JANZ", "300.0", "310.0", "(3)%", "—", "1%"]]


def test_two_footnote_marks_leave_a_header_a_header_and_no_change_is_zero():
    column = {"column_header": "(?<!Adjusted )Operational Change", "unit": "percent"}
    assert read(GROWTH, "Generics", YEAR_END, label=Q4, **column).value == -3.0
    zero = read(GROWTH, "Developed Markets", YEAR_END, label=Q4, **column)
    assert zero.status == ONE and zero.value == 0.0 and zero.locator["printed_zero"]
    assert read(GROWTH, "JANZ", YEAR_END, label=Q4, **column).status == NONE  # a dash alone is no figure
    assert read(GROWTH, "Developed Markets", YEAR_END, label=Q4).value == 2247.4e6
