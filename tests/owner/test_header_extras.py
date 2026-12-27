"""Header rows with a cell besides their years: a footnote number of its own (FirstEnergy) and a comparison (PPL)."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import NONE, ONE, resolve_table
from kpi_extractor.owner.sources import TableSource
from kpi_extractor.owner.table_blocks import without_mark

QUARTER = date(2026, 9, 30)
SERVICE = TableSource(anchor="total revenues", row="Retail", section="Generation sales", scale=1e6)
SEGMENT = TableSource(anchor="by reportable segment", row="Kentucky Regulated", scale=1e6)


def service(header):
    return [["", "", "For the Three Months Ended September 30,", "", "", ""], header, ["", "", "(In millions)", "", "", ""],
            ["Distribution services", "", "$1,356", "2", "$1,239", "$117"], ["Generation sales:", "", "", "", "", ""],
            ["Retail", "", "851", "", "732", "119"], ["Total Revenues", "", "$2,253", "", "$2,020", "$233"]]


def read(rows, source, end, duration, label=None, annual=False, context="Distribution segment's total revenues by reportable segment"):
    table = Table("T1", context, rows)
    table.period_end, table.annual = QUARTER if not annual else date(2025, 12, 31), annual
    return resolve_table(Document("https://www.sec.gov/x.htm", tables={"T1": table}), source, end, duration, label=label)


@pytest.mark.parametrize("mark", ["2", "(2)"])
def test_a_footnote_number_in_a_cell_of_its_own_leaves_the_years_a_header(mark):
    rows = service(["Revenues by Type of Service", mark, "2026", "", "2025", "Increase (Decrease)"])
    assert (read(rows, SERVICE, QUARTER, "quarter").status, read(rows, SERVICE, QUARTER, "quarter").value) == (ONE, 851e6)
    assert read(rows, SERVICE, date(2025, 9, 30), "quarter").value == 732e6
    assert read(rows, SERVICE, QUARTER, "ytd").status == NONE


def test_only_one_digit_right_before_two_years_is_a_mark():
    assert without_mark(["2", "2026", "", "2025"]) == ["2026", "2025"]
    for cells in (["2026", "2025"], ["12", "2026", "2025"], ["2", "2026", "Change"], ["2", "3", "2026", "2025"], ["2", "2026"]):
        assert without_mark(cells) == cells


def segments(years, corner=""):
    return [["", "", "", "Change"], [corner, *years], ["Kentucky Regulated", "$693", "$624", "$69"]]


@pytest.mark.parametrize("compared", ["2025 vs. 2024", "2025 v. 2024", "2025 versus 2024"])
def test_a_comparison_beside_an_annual_reports_years(compared):
    rows = segments(("2025", "2024", compared))
    assert read(rows, SEGMENT, date(2025, 12, 31), "fy", ("2025", "FY"), annual=True).value == 693e6
    assert read(rows, SEGMENT, date(2024, 12, 31), "fy", ("2024", "FY"), annual=True).value == 624e6
    assert read(rows, SEGMENT, date(2025, 12, 31), "quarter", ("2025", "Q4"), annual=True).status == NONE


@pytest.mark.parametrize("years", [("2025", "2025 vs. 2024", ""), ("2025", "2024", "After 2030"), ("2025", "2024", "2026-2027")])
def test_other_words_beside_the_years_give_nothing(years):
    assert read(segments(years), SEGMENT, date(2025, 12, 31), "fy", ("2025", "FY"), annual=True).status == NONE
