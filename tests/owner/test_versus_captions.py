"""Corteva's price, volume and currency tables: the period is "Q2 2026 vs. Q2 2025" over undated columns, a column's name
stands on two rows, and "—%" is split over two cells. Rows are copied from its Q2 2026 release (2026-07-30), its Q3 2026 10-Q
and its FY2025 10-K."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import NONE, ONE, resolve_table
from kpi_extractor.owner.sources import TableSource
from kpi_extractor.owner.validate import check

TITLE = "Reconciliation of Non-GAAP Measures (Dollars in millions, except per share amounts)"


def head(caption, label=""):
    return [[label, caption, "", "", "", "", "", "Percent Change Due To:", "", "", "", "", "", "", ""],
            ["", "Net Sales Change (GAAP)", "", "", "Organic Change 1(Non-GAAP)", "", "", "Price &", "", "", "", "", "", "Portfolio /", ""],
            ["", "$", "%", "", "$", "%", "", "Product Mix", "", "Volume", "", "Currency", "", "Other", ""]]


REGION = ["REGION", *[""] * 14]
SEED = ["SEED", *[""] * 14]
AMERICA = ["North America", "$(81)", "(2)%", "", "$(90)", "(2)%", "", "2%", "", "(4)%", "", "—", "%", "—", "%"]
LATIN = ["Latin America", "7", "1%", "", "(45)", "(7)%", "", "(7)%", "", "—", "%", "8%", "", "—", "%"]
SEED_AMERICA = ["North America", "$(50)", "(1)%", "", "$(55)", "—", "%", "3%", "", "(3)%", "", "—", "%", "1%", ""]
RELEASE = [["", "PRICE - VOLUME - CURRENCY ANALYSIS", *[""] * 13], REGION, *head("Q2 2026 vs. Q2 2025"), AMERICA, LATIN,
           SEED, *head("Q2 2026 vs. Q2 2025"), SEED_AMERICA]
REPORT = [["Seed", "Q3 2026 vs. Q3 2025", "", "Percent Change Due To:", "", "", "", "", ""],
          ["", "Net Sales Change", "", "Price &", "", "", "", "Portfolio /", ""],
          ["($ In millions)", "$", "%", "Product Mix", "Volume", "Currency", "", "Other", ""],
          ["North America", "$17", "10%", "19%", "(9)%", "—", "%", "—", "%"]]
QUARTER = ("2026", "Q2")


def read(rows, header, row="North America", label=QUARTER, duration="quarter", section="REGION", context=TITLE, anchor="Non-GAAP",
         end=date(2026, 6, 30)):
    document = Document("https://www.sec.gov/x.htm", tables={"T1": Table("T1", context, rows)})
    source = TableSource(anchor=anchor, row=row, section=section, unit="percent", column_header=header)
    return resolve_table(document, source, end, duration, label=label)


@pytest.mark.parametrize("header, america, latin", [
    ("Product Mix", 2.0, -7.0), ("^Volume$", -4.0, 0.0), ("^Currency$", 0.0, 8.0), ("Portfolio / Other", 0.0, 0.0),
    (r"Organic Change.*%$", -2.0, -7.0), (r"Net Sales Change.*%$", -2.0, 1.0)])
def test_each_column_is_found_by_its_own_words(header, america, latin):
    assert (read(RELEASE, header).status, read(RELEASE, header).value) == (ONE, america)
    assert read(RELEASE, header, "Latin America").value == latin


def test_a_section_reads_its_own_block():
    assert read(RELEASE, "Product Mix", section="SEED").value == 3.0
    assert read(RELEASE, r"Organic Change.*%$", section="SEED").value == 0.0


def test_the_reports_table_is_read_by_the_same_words():
    anchor, more = r"^Seed Q\d", dict(section=None, label=("2026", "Q3"), end=date(2026, 9, 30))
    assert read(REPORT, "Product Mix", anchor=anchor, **more).value == 19.0
    assert read(REPORT, "^Volume$", anchor=anchor, **more).value == -9.0
    assert read(REPORT, "^Currency$", anchor=anchor, **more).value == 0.0


@pytest.mark.parametrize("label", [("2025", "Q2"), ("2026", "Q3"), ("2026", "FY"), ("2026", "Q1")])
def test_another_period_reads_nothing(label):
    assert read(RELEASE, "Product Mix", label=label).status == NONE


@pytest.mark.parametrize("caption", ["Six Months 2026 vs. Six Months 2025", "First Half 2026 vs. First Half 2025",
                                     "Nine Months 2026 vs. Nine Months 2025"])
def test_a_year_to_date_block_is_never_the_quarter_or_the_year(caption):
    rows = [REGION, *head(caption), AMERICA]
    assert read(rows, "Product Mix").status == NONE
    assert read(rows, "Product Mix", label=("2026", "FY"), duration="fy").status == NONE


@pytest.mark.parametrize("caption", ["Twelve Months 2025 vs. Twelve Months 2024", "2025 vs. 2024",
                                     "Year Ended December 31, 2025 vs. 2024"])
def test_the_year_is_read_from_its_own_block(caption):
    rows, year = [REGION, *head(caption), AMERICA], dict(label=("2025", "FY"), duration="fy", end=date(2025, 12, 31))
    assert read(rows, "Product Mix", **year).value == 2.0
    assert read(rows, "Product Mix", label=("2025", "Q4"), end=date(2025, 12, 31)).status == NONE


def test_a_header_naming_two_columns_or_none_reads_nothing():
    assert read(RELEASE, "Volume|Currency").status == NONE
    assert read(RELEASE, "Acquisitions").status == NONE


def test_without_the_companys_calendar_nothing_is_dated():
    assert read(RELEASE, "Product Mix", label=None).status == NONE


def test_a_comparison_that_heads_a_column_is_no_caption():
    """"2026 | 2025 | 2026 vs. 2025" under "Three Months Ended": the last is a change column, not the year's block."""
    rows = [["", "Three Months Ended June 30,", "", ""], ["", "2026", "2025", "2026 vs. 2025"], ["Service", "110", "100", "10%"]]
    assert read(rows, "2026 vs", row="Service", label=("2026", "FY"), duration="fy", section=None).status == NONE
    alone = [["", "Three Months Ended June 30,"], ["", "2026 vs. 2025"], ["", "Organic"], ["Service", "10%"]]
    assert read(alone, "Organic", row="Service", label=("2026", "FY"), duration="fy", section=None).status == NONE


def test_a_dash_alone_is_no_figure_and_a_printed_zero_is_one():
    rows = [REGION, *head("Q2 2026 vs. Q2 2025"), ["North America", "—", "", "", "", "", "", "—", "", "0%", "", "—%", "", "", ""]]
    assert read(rows, "Product Mix").status == NONE
    assert (read(rows, "^Volume$").value, read(rows, "^Currency$").value) == (0.0, 0.0)


def test_a_printed_zero_passes_the_lines_check():
    document = Document("https://www.sec.gov/x.htm", tables={"T1": Table("T1", TITLE, RELEASE)})
    source = TableSource(anchor="Non-GAAP", row="North America", section="REGION", unit="percent", column_header="^Currency$")
    found = resolve_table(document, source, date(2026, 6, 30), "quarter", label=QUARTER)
    line = {"kpi_key": "north_america_currency", "kpi_label": "North America: currency", "unit": "percent", "value": 1.0}
    assert found.locator["printed_zero"] and check(line, source, found, document) == []
