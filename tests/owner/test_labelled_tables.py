"""Undated tables read by the period's fiscal label (owner/labelled_tables.py): a title naming it, and years alone in a 10-K."""
from __future__ import annotations

from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import MANY, NONE, ONE, resolve_table
from kpi_extractor.owner.sources import TableSource

END = date(2025, 12, 31)
# IFF, 8-K of 2026-02-11: two tables that differ only in their titles; the 2023 releases order the columns another way.
HEAD = [["", "Reported (GAAP)", "Comparable Currency Neutral (Non-GAAP)1 2", "Adjusted (Non-GAAP)1", "Comparable Currency NeutralAdjusted (Non-GAAP)1 2"],
        ["", "Sales", "Sales", "Operating EBITDA", "Operating EBITDA"]]
YEAR = HEAD + [["Taste", "2%", "4%", "4%", "10%"], ["Scent", "2%", "3%", "(6)%", "2%"]]
QUARTER = HEAD + [["Taste", "2%", "2%", "8%", "17%"], ["Scent", "6%", "4%", "0%", "1%"]]
GROWTH = dict(anchor=r"(?:\w+ Quarter|Full year) \d{4} Segment Summary", row="Scent", unit="percent",
              column_header="^Comparable Currency Neutral.*Sales$")


def _growth(label, duration="quarter", first="Full year 2025", second="Fourth Quarter 2025", **source):
    tables = {"T0": Table("T0", f"Net debt at the end of the fourth quarter was 2.6x. {first} Segment Summary: Growth vs. Prior Year", YEAR),
              "T1": Table("T1", f"{second} Segment Summary: Growth vs. Prior Year", QUARTER)}
    return resolve_table(Document("https://www.sec.gov/x.htm", tables=tables), TableSource(**{**GROWTH, **source}), END, duration, label=label)


@pytest.mark.parametrize("label, duration, value", [(("2025", "FY"), "fy", 3.0), (("2025", "Q4"), "quarter", 4.0)])
def test_the_title_names_the_period_and_the_header_the_measure(label, duration, value):
    found = _growth(label, duration)
    assert (found.status, found.value) == (ONE, value)


def test_a_title_of_another_period_or_of_none_is_not_read():
    assert _growth(("2024", "Q4")).status == NONE
    assert _growth(("2025", "Q3")).status == NONE
    assert _growth(None).status == NONE
    assert _growth(("2025", "Q4"), first="Recent", second="Recent", anchor="Segment Summary").status == NONE


def test_a_header_that_two_columns_match_is_not_read():
    assert _growth(("2025", "Q4"), column_header="Comparable Currency Neutral").status == NONE


def test_two_tables_of_one_title_that_differ_are_not_settled():
    assert _growth(("2025", "Q4"), first="Fourth Quarter 2025").status == MANY


# IFF, 10-K for 2025.
SALES = [["", "Net Sales by Geographic Area", "", ""], ["(DOLLARS IN MILLIONS)", "2025", "2024", "2023"],
         ["Net sales related to the U.S.", "$3,075", "$3,219", "$3,185"]]


def _sales(label=("2025", "FY"), duration="fy", annual=True, rows=SALES, context="Net sales are attributed to regions as follows:", **source):
    document = Document("https://www.sec.gov/x.htm", tables={"T0": Table("T0", context, rows)})
    document.set_period(END, annual=annual)
    return resolve_table(document, TableSource(anchor="Geographic Area", row="Net sales related to the U.S.", scale=1e6, **source),
                         END, duration, label=label)


def test_a_years_only_header_in_an_annual_report_is_the_fiscal_years():
    assert _sales().value == pytest.approx(3_075e6)
    assert _sales(("2024", "FY")).value == pytest.approx(3_219e6)


@pytest.mark.parametrize("changed", [
    {"annual": False}, {"label": ("2025", "Q4"), "duration": "quarter"}, {"label": ("2022", "FY")}, {"label": None},
    {"context": "Net sales for the fourth quarter were as follows:"},
    {"rows": [["Three Months", "", "", ""], *SALES]},
])
def test_a_years_only_header_is_not_read_elsewhere(changed):
    assert _sales(**changed).status == NONE
