"""A header row of years whose last heading carries a footnote mark, "2026 | 2025 | Change(1)" (Paychex's Q2 fiscal 2027
10-Q, funds held for clients): the mark's digit made it the first row of figures, so no column had a date."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import ONE, _years_row, resolve_table
from kpi_extractor.owner.sources import TableSource

ROWS = [["", "For the three months ended", "", "", "For the six months ended", "", ""],
        ["", "November 30,", "", "", "November 30,", "", ""],
        ["$ in millions", "2026", "2025", "Change(1)", "2026", "2025", "Change(1)"],
        ["Average investment balances:", "", "", "", "", "", ""],
        ["Funds held for clients", "$5,253.9", "$5,353.2", "(2)%", "$5,327.8", "$5,376.6", "(1)%"],
        ["Total", "$6,499.7", "$7,036.3", "(8)%", "$6,571.1", "$7,106.6", "(8)%"],
        ["Average interest rates earned (exclusive of net realized (losses)/gains):", "", "", "", "", "", ""],
        ["Funds held for clients", "3.8%", "3.5%", "", "3.7%", "3.5%", ""]]


@pytest.mark.parametrize("section, unit, scale, value", [("Average investment balances:?", "amount", 1e6, 5253.9e6),
                                                          ("Average interest rates earned.*", "percent", 1.0, 3.8)])
def test_the_quarter_is_read_under_each_heading(section, unit, scale, value):
    document = Document("https://www.sec.gov/x.htm", tables={"T1": Table("T1", "portfolios were as follows:", ROWS)})
    source = TableSource(anchor="portfolios were as follows", section=section, row="Funds held for clients", unit=unit, scale=scale)
    found = resolve_table(document, source, date(2026, 11, 30), "quarter")
    assert (found.status, found.value) == (ONE, value)


def test_figures_beside_a_year_are_still_a_row_of_figures():
    assert _years_row(["$ in millions", "2026", "2025", "Change(1)"])
    assert not _years_row(["Year opened", "2026", "(12)"])
    assert not _years_row(["Year opened", "2026", "$5"])
