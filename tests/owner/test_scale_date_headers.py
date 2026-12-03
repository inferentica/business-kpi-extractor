"""A header row of full dates under a scale label (owner/resolve.py). Fixtures are the first rows of Levi's release
highlights tables (8-Ks of 2026-04-07 and 2026-10-07): "($ millions) | August 30,2026 | August 31,2025 | ..." was
taken for the first row of figures, so no column had a date."""
import gzip
from datetime import date
from pathlib import Path

import pytest

from kpi_extractor.documents.document import Table, parse_document
from kpi_extractor.owner.resolve import NONE, ONE, _columns, _first_data_row, resolve_table
from kpi_extractor.owner.sources import TableSource

FIXTURES = Path(__file__).parent / "fixtures"
COMP = TableSource(anchor="Highlights include", row="DTC Comparable Sales Growth", unit="percent")
REVENUE = TableSource(anchor="Highlights include", row="Net revenues", scale=1e6)


def _doc(name):
    return parse_document(gzip.open(FIXTURES / name, "rt").read(), f"https://www.sec.gov/{name}")


@pytest.mark.parametrize("name, end, value", [
    ("levi_q3_2026_8k_highlights.htm.gz", date(2026, 8, 30), 0.4),
    ("levi_q1_2026_8k_highlights.htm.gz", date(2026, 3, 1), 7.0),
])
def test_the_quarters_percent_is_read_from_its_dated_column(name, end, value):
    found = resolve_table(_doc(name), COMP, end, "quarter")
    assert (found.status, found.value, found.locator["col"], found.locator["column_date"]) == (ONE, value, 1, end.isoformat())


def test_another_quarter_finds_no_column():
    found = resolve_table(_doc("levi_q3_2026_8k_highlights.htm.gz"), COMP, date(2026, 11, 29), "quarter")
    assert found.status == NONE and found.basis


def test_dates_that_slid_over_other_columns_are_not_read():
    # The nine-month dates start under "% Increase Organic Net Revenues": 2025's would sit over 2026's $4,914.
    document = _doc("levi_q3_2026_8k_highlights.htm.gz")
    for end in (date(2025, 8, 31), date(2026, 8, 30)):
        assert resolve_table(document, REVENUE, end, "ytd").status == NONE
    assert resolve_table(document, REVENUE, date(2026, 8, 30), "quarter").value == 1610e6
    assert resolve_table(document, REVENUE, date(2025, 8, 31), "quarter").value == 1543e6


def test_aligned_dates_keep_every_column():
    table = Table("T", "", [["", "Three Months Ended", "", "Nine Months Ended", ""],
                            ["(in millions)", "August 30, 2026", "August 31, 2025", "August 30, 2026", "August 31, 2025"],
                            ["Net revenues", "1,610", "1,543", "4,914", "4,516"]])
    assert _first_data_row(table) == 2
    assert [(info[0], info[1]) for info in _columns(table).values()] == [
        ([date(2026, 8, 30)], "quarter"), ([date(2025, 8, 31)], "quarter"),
        ([date(2026, 8, 30)], "ytd"), ([date(2025, 8, 31)], "ytd")]


@pytest.mark.parametrize("label, cells", [
    ("Maturity date", ["June 1, 2030", "June 1, 2031"]),  # not a scale label: still a row of the table
    ("($ millions)", ["June 1, 2030", "1,200"]),  # a figure beside the date: a row of figures
])
def test_other_rows_with_dates_stay_data_rows(label, cells):
    assert _first_data_row(Table("T", "", [[label, *cells], ["Net revenues", "1", "2"]])) == 0
