"""Solventum's sales-change tables: footnote numbers set right against header words, a quarter's block and a year to
date's in one table, and a title that names both."""
from datetime import date

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import NONE, ONE, resolve_table
from kpi_extractor.owner.sources import TableSource
from kpi_extractor.owner.table_blocks import unmarked

NAMES = ["Reported growth", "Constant currency2", "Other3", "Organic growth"]
GROWTH = TableSource(anchor="Net Sales for", row="MedSurg", unit="percent", column_header="Organic growth")
SALES = TableSource(anchor="Net Sales for", row="MedSurg", scale=1e6)


def block(caption, years, sales, growth, corner="(Dollars in millions)"):
    return [["", caption, "", "Increase/(Decrease)", "", "", ""], [corner, *years, *NAMES],
            ["MedSurg", *sales, "12.7", "11.6", "2.7", growth],
            ["Purification and Filtration", "—", "189", "NM", "NM", "NM", "NM"]]


def quarter(title="Net Sales for Second Quarter*", **kwargs):
    return [["", title, "", "", "", "", ""],
            *block("Three months ended June 30,", ("2026", "2025"), ("$1,372", "$1,218"), "8.9", **kwargs)]


def both():
    return [*quarter("Net Sales for Second Quarter and First Six Months*"),
            *block("Six months ended June 30,", ("2026", "2025"), ("$2,607", "$2,375"), "5.1")]


def read(rows, source=GROWTH, end=date(2026, 6, 30), duration="quarter"):
    return resolve_table(Document("https://www.sec.gov/x.htm", tables={"T1": Table("T1", "", rows)}), source, end, duration)


def test_a_number_set_against_a_header_word_is_a_footnote():
    assert [unmarked(cell) for cell in ("Constant currency2", "Other3", "Q2", "2026", "FY26")] == \
        ["Constant currency", "Other", "Q2", "2026", "FY26"]
    assert (read(quarter()).status, read(quarter()).value) == (ONE, 8.9)


def test_each_block_reads_under_its_own_header():
    assert (read(both()).status, read(both()).value) == (ONE, 8.9)
    assert read(both(), duration="ytd").value == 5.1
    assert read(both(), SALES).value == 1372e6
    assert read(both(), SALES, duration="ytd").value == 2607e6


def test_the_year_ago_quarter_takes_no_growth():
    assert read(both(), SALES, end=date(2025, 6, 30)).value == 1218e6
    assert read(both(), end=date(2025, 6, 30)).status == NONE


def test_growth_not_meaningful_gives_nothing():
    source = GROWTH.model_copy(update={"row": "Purification and Filtration"})
    assert read(both(), source).status == NONE


def test_another_periods_block_gives_nothing():
    rows = [quarter()[0], *block("Six months ended June 30,", ("2026", "2025"), ("$2,607", "$2,375"), "5.1")]
    assert read(rows).status == NONE
