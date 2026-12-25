"""Blocks dated only by the sentence over their table (owner/sentence_periods.py), copied from West Pharmaceutical's third
quarter 2026 release."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import NONE, ONE, resolve_table
from kpi_extractor.owner.sources import TableSource

END, LAST = date(2026, 9, 30), date(2025, 9, 30)
TITLE = "Segment Organic Net Sales by Market Group (6) The following table presents net sales by market group, "
QUARTER = TITLE + "for the three months ended September 30, 2026 and 2025:"
NINE = QUARTER + " The following table presents net sales by market group, for the nine months ended September 30, 2026 and 2025:"
HEAD = ["2026", "", "2025", "Change", "Percentage Change"]
BLOCKS = [["Biologics", *HEAD],
          ["Reported net sales", "$379.3", "", "$329.1", "$50.2", "15.3%"],
          ["Less: Foreign exchange", "(1.2)", "", "—", "(1.2)", ""],
          ["Organic net sales(6)", "$368.7", "`", "$299.3", "$69.4", "23.2%"],
          ["Generics", *HEAD],
          ["Reported net sales", "$128.2", "", "$135.9", "$(7.7)", "(5.7)%"],
          ["Less: Foreign exchange", "(1.6)", "", "—", "(1.6)", ""],
          ["Organic net sales(6)", "$129.8", "", "$135.9", "$(6.1)", "(4.5)%"]]
BLOCKS_NINE = [["Biologics", "2026", "2025", "Change", "Percentage Change"],
               ["Reported net sales", "$1,108.6", "$886.1", "$222.5", "25.1%"],
               ["Organic net sales(6)", "$1,079.4", "$856.3", "$223.1", "26.1%"]]


def read(section="Biologics", row="Reported net sales", end=END, duration="quarter", context=QUARTER, rows=BLOCKS, **change):
    tables = {"T1": Table("T1", context, rows), "T2": Table("T2", NINE, BLOCKS_NINE)}
    source = TableSource(anchor="by market group", section=section, row=row, scale=change.pop("scale", 1e6), **change)
    return resolve_table(Document("https://www.sec.gov/x.htm", tables=tables), source, end, duration)


def growth(section="Biologics", **change):
    return read(section, "Organic net sales", unit="percent", scale=1.0, column_header="Percentage Change", **change)


def test_each_block_is_read_for_the_sentences_period():
    assert read().value == 379.3e6
    assert read("Generics").value == 128.2e6
    assert read(end=LAST).value == 329.1e6
    assert read(duration="ytd").value == 1108.6e6


def test_growth_is_the_sentences_own_years_alone():
    assert growth().value == 23.2
    assert growth("Generics").value == -4.5
    assert growth(duration="ytd").value == 26.1
    assert growth(end=LAST).status == NONE


@pytest.mark.parametrize("change", [{"end": date(2026, 6, 30)}, {"duration": "fy"}, {"section": "Pharma"},
                                    {"end": date(2024, 9, 30)}])
def test_another_period_or_block_gives_nothing(change):
    assert read(**change).status == NONE


@pytest.mark.parametrize("context", [
    TITLE,  # no period at all
    QUARTER + " Net sales rose on demand for components.",  # the sentence is about something before this table
    TITLE + "for the periods shown:"])
def test_a_table_the_sentence_does_not_introduce_stays_undated(context):
    assert read(context=context).status == NONE


def test_header_years_the_sentence_does_not_name_are_not_dated():
    other = [[cell.replace("2025", "2024") for cell in row] for row in BLOCKS]
    assert read(rows=other).status == NONE


def test_a_percent_needs_its_column_named():
    assert read(row="Organic net sales", unit="percent", scale=1.0).status == NONE


def test_a_full_year_sentence_with_both_dates():
    context = TITLE + "for the year ended December 31, 2026 compared to December 31, 2025 (in millions):"
    assert read(end=date(2026, 12, 31), duration="fy", context=context).status == ONE
