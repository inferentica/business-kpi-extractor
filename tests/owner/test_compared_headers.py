"""Header rows that date some columns and compare the rest (owner/compared_headers.py), copied from Regions' fourth quarter
2025 supplement, and Fortive's core revenue growth, a table of percents alone (owner/period_groups.py)."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.fiscal_headers import header_label
from kpi_extractor.owner.resolve import NONE, ONE, resolve_table
from kpi_extractor.owner.sources import TableSource

END, THIRD, LAST = date(2025, 12, 31), date(2025, 9, 30), date(2024, 12, 31)
Q4, YEAR = ("2025", "Q4"), ("2025", "FY")
AVERAGE = [["", "Average Balances", *[""] * 8],
           ["($ amounts in millions, net of unearned income)", "4Q25", "3Q25", "2Q25", "1Q25", "4Q24", "4Q25 vs. 3Q25", "",
            "4Q25 vs. 4Q24", ""],
           ["Home equity—lines of credit", "$3,219", "$3,197", "$3,181", "$3,172", "$3,168", "$22", "0.7 %%", "$51", "1.6 %%"]]
AVERAGE_YEAR = [["", "Average Balances", "", "", ""], ["", "Twelve Months Ended December 31", "", "", ""],
                ["($ amounts in millions)", "2025", "2024", "2025 vs. 2024", ""],
                ["Home equity—lines of credit", "$3,192", "$3,170", "$22", "0.7 %%"]]
MORTGAGE = [["", "Quarter Ended", *[""] * 9],
            ["($ amounts in millions)", "12/31/2025", "9/30/2025", "6/30/2025", "3/31/2025", "12/31/2024", "", "4Q25 vs. 3Q25", "",
             "4Q25 vs. 4Q24", ""],
            ["Loan servicing", "47", "47", "47", "47", "48", "", "—", "— %", "(1)", "(2.1)%%"],
            ["Total mortgage income", "$32", "$38", "$48", "$40", "$35", "", "$(6)", "(15.8)%%", "$(3)", "(8.6)%%"],
            ["Mortgage production - purchased", "71.7 %%", "81.4 %%", "82.5 %%", "82.9 %%", "82.3 %%", *[""] * 5]]
GROWTH = [["", "Three Months Ended", *[""] * 7],
          ["", "December 31, 2025", "", "", "", "December 31, 2024", "", "", ""],
          ["", "Intelligent Operating Solutions", "Advanced Healthcare Solutions", "", "Total Fortive",
           "Intelligent Operating Solutions", "Advanced Healthcare Solutions", "", "Total Fortive"],
          ["Total Revenue Growth (GAAP)", "5.3%", "3.2%", "", "4.6%", "4.3%", "3.2%", "", "3.9%"],
          ["Acquisitions and divestitures", "0.4%", "—", "%", "0.2%", "(0.2)%", "—", "%", "(0.2)%"],
          ["Core Revenue Growth (Non-GAAP)", "4.1%", "1.6%", "", "3.3%", "4.4%", "4.7%", "", "4.5%"]]


def read(rows, row, end=END, duration="quarter", label=Q4, unit="amount", **change):
    tables = {f"T{index}": Table(f"T{index}", "Supplement", part) for index, part in enumerate(rows, 1)}
    source = TableSource(anchor="Supplement", row=row, unit=unit, scale=1e6 if unit == "amount" else 1.0, **change)
    return resolve_table(Document("https://www.sec.gov/x.htm", tables=tables), source, end, duration, label=label)


@pytest.mark.parametrize("text, label", [("3Q26", ("2026", "Q3")), ("4Q 2025", ("2025", "Q4")), ("Q1 '26", ("2026", "Q1")),
                                         ("3Q26 vs. 2Q26", None), ("3Q26 Average", None), ("2026", None)])
def test_a_bare_quarter_is_a_period_only_alone(text, label):
    assert header_label(text) == label


def test_quarters_and_the_year_are_read_beside_their_comparisons():
    both, row = [AVERAGE, AVERAGE_YEAR], "Home equity—lines of credit"
    assert read(both, row).value == 3219e6
    assert read(both, row, THIRD, label=("2025", "Q3")).value == 3197e6
    assert read(both, row, LAST, label=("2024", "Q4")).value == 3168e6
    assert read(both, row, duration="fy", label=YEAR).value == 3192e6
    assert read(both, row, LAST, "fy", ("2024", "FY")).value == 3170e6


def test_dates_under_a_duration_are_read_beside_quarter_comparisons():
    assert read([MORTGAGE], "Total mortgage income").value == 32e6
    assert read([MORTGAGE], "Total mortgage income", LAST, label=("2024", "Q4")).value == 35e6
    assert read([MORTGAGE], "Mortgage production - purchased", unit="percent").value == 71.7


def test_a_period_or_a_span_the_header_does_not_name_reads_nothing():
    assert read([AVERAGE], "Home equity—lines of credit", label=None).status == NONE
    assert read([AVERAGE], "Home equity—lines of credit", duration="fy", label=YEAR).status == NONE
    assert read([MORTGAGE], "Loan servicing", duration="fy", label=YEAR).status == NONE
    assert read([MORTGAGE], "Loan servicing", date(2024, 9, 30), label=("2024", "Q3")).status == NONE
    assert read([[["", *MORTGAGE[0][2:], ""], *MORTGAGE[1:]]], "Loan servicing").status == NONE  # dates with no span over them


def test_an_amount_under_the_date_is_not_read_as_a_percent():
    rows = [MORTGAGE[0], MORTGAGE[1], ["Commercial and industrial", "474", "524", "391", "418", "408", "", "", "", "", ""]]
    assert read([rows], "Commercial and industrial", unit="percent").status == NONE


def test_a_row_with_any_other_figure_is_no_header():
    rows = [AVERAGE[0], [*AVERAGE[1][:6], "1.5", *AVERAGE[1][7:]], AVERAGE[2]]
    assert read([rows], "Home equity—lines of credit").status == NONE


@pytest.mark.parametrize("segment, now, ago", [("Intelligent", 4.1, 4.4), ("Advanced", 1.6, 4.7), ("Total", 3.3, 4.5)])
def test_a_table_of_percents_alone_is_read_by_period_and_segment(segment, now, ago):
    row = r"Core Revenue Growth \(Non-GAAP\)"
    found = read([GROWTH], row, unit="percent", column_header=segment)
    assert (found.status, found.value) == (ONE, now)
    assert read([GROWTH], row, LAST, label=("2024", "Q4"), unit="percent", column_header=segment).value == ago
