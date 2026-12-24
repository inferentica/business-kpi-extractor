"""Ingersoll Rand, December 2026: a growth table that prints only percents under each segment's heading, its year-end
release with "(Unaudited)" beside the period's caption."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import MANY, NONE, ONE, resolve_table
from kpi_extractor.owner.sources import TableSource

END = date(2025, 12, 31)


def growth(corner="(Unaudited)", caption="Three Month Period Ended December 31, 2025"):
    rows = [[corner, caption, ""], ["", "Orders", "Revenue"],
            ["Ingersoll Rand", "", ""], ["Organic growth", "1.1%", "2.9%"], ["Impact of acquisitions", "4.4%", "4.0%"],
            ["Industrial Technologies & Services", "", ""], ["Organic growth", "1.0%", "2.7%"],
            ["Impact of foreign currency", "(0.2%)", "3.3%"],
            ["Precision & Science Technologies", "", ""], ["Organic growth", "1.4%", "3.7%"]]
    return Table("t1", "ORDERS AND REVENUE GROWTH BY SEGMENT(1)", rows)


def read(section, measure, table=None, end=END, duration="quarter", **update):
    table = table or growth()
    source = TableSource(anchor="GROWTH BY SEGMENT", section=section, row="Organic growth", unit="percent",
                         column_header=rf"\b{measure}\b").model_copy(update=update)
    return resolve_table(Document("https://www.sec.gov/x.htm", tables={"t1": table}), source, end, duration)


@pytest.mark.parametrize("corner", ["(Unaudited)", "Unaudited", ""])
@pytest.mark.parametrize("section,measure,value", [
    ("Industrial Technologies & Services", "Orders", 1.0), ("Industrial Technologies & Services", "Revenue", 2.7),
    ("Precision & Science Technologies", "Orders", 1.4), ("Precision & Science Technologies", "Revenue", 3.7)])
def test_a_percent_section_ends_at_the_next_heading(corner, section, measure, value):
    found = read(section, measure, growth(corner))
    assert (found.status, found.value) == (ONE, value)


def test_without_a_section_the_repeated_row_stays_open():
    assert read(None, "Orders").status == MANY


def test_another_period_or_duration_reads_nothing():
    assert read("Precision & Science Technologies", "Orders", end=date(2024, 12, 31)).status == NONE
    assert read("Precision & Science Technologies", "Orders", duration="fy").status == NONE


def test_a_row_of_the_tables_figures_is_no_header():
    """Another label beside a date stays a row of figures: only a scale, a header word or "(Unaudited)" opens a header."""
    assert read("Precision & Science Technologies", "Orders", growth("Maturity date")).status == NONE
