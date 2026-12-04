"""A header over blank cells, in the owner-locked refresh's table reader (owner/resolve.py). The rows are Martin Marietta's
Q3 2026 earnings release (8-K, 2026-11-04, its first table): the label of row 0 reads "(in millions, except per share and per
ton data)", its cells "Quarter Ended September 30," and "Nine Months Ended September 30," with no year, and the years
("2026", "2025") sit in row 1, one column left of the figures they head. The header row was taken for the first row of
figures, so no column had a date and the shipments, price per ton and gross profit per ton were never read."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import NONE, ONE, _columns, _first_data_row, resolve_table
from kpi_extractor.owner.sources import TableSource

ROWS = [
    ['(in millions, except per share and per ton data)', '', 'Quarter Ended September 30,', '', '', '', '', '', 'Nine Months Ended September 30,', '', '', '', ''],
    ['', '2026', '', '2025', '', '% Change', '', '2026', '', '2025', '', '% Change', ''],
    ['Revenues4', '', '$2,369', '', '$1,846', '', '28%', '', '$5,678', '', '$4,617', '', '23%'],
    ['Net earnings from continuing operations attributable to Martin Marietta5', '', '$256', '', '$361', '', '(29)%', '', '$592', '', '$757', '', '(22)%'],
    ['Adjusted EBITDA from continuing operations1', '', '$808', '', '$667', '', '21%', '', '$1,809', '', '$1,551', '', '17%'],
    ['Earnings per diluted share from continuing operations5', '', '$3.94', '', '$5.97', '', '(34)%', '', '$9.55', '', '$12.49', '', '(23)%'],
    ['Adjusted earnings per diluted share from continuing operations1', '', '$5.47', '', '$6.12', '', '(11)%', '', '$12.48', '', '$12.64', '', '(1)%'],
    ['Aggregates product line', '', '', '', '', '', '', '', '', '', '', '', ''],
    ['Shipments (tons)', '', '67.1', '', '57.9', '', '16%', '', '172.6', '', '149.6', '', '15%'],
    ['Average selling price per ton (ASP)3', '', '$22.41', '', '$23.24', '', '(4)%', '', '$22.85', '', '$23.37', '', '(2)%'],
    ['Revenues4', '', '$1,662', '', '$1,458', '', '14%', '', '$4,337', '', '$3,780', '', '15%'],
    ['Gross profit2', '', '$512', '', '$531', '', '(4)%', '', '$1,217', '', '$1,257', '', '(3)%'],
]
SHIPMENTS = TableSource(anchor="Highlights", section="Aggregates product line:?", row=r"Shipments \(tons\)", scale=1e6)
ASP = TableSource(anchor="Highlights", section="Aggregates product line:?", row=r"Average selling price per ton(?: \(ASP\))? ?\d?",
                  unit="count")


def _document(rows):
    table = Table("T0", "Third-Quarter and Nine Months Ended September 30, 2026 Highlights", rows)
    return Document(source_url="https://www.sec.gov/mlm.htm", tables={"T0": table}, order=["T0"])


def _widened(rows, extra=2):
    """The same table with blank columns added after the label: every index moves, the pairing of years and figures not."""
    return [[row[0]] + [""] * extra + row[1:] for row in rows]


def test_the_header_row_with_an_except_label_is_no_row_of_figures():
    assert _first_data_row(Table("T0", "", ROWS)) == 2


def test_the_years_date_the_figures_to_their_right():
    columns = _columns(Table("T0", "", ROWS))
    dated = {col: (info[0], info[1]) for col, info in columns.items() if info[0]}
    assert dated == {2: ([date(2026, 9, 30)], "quarter"), 4: ([date(2025, 9, 30)], "quarter"),
                     8: ([date(2026, 9, 30)], "ytd"), 10: ([date(2025, 9, 30)], "ytd")}


@pytest.mark.parametrize("extra", [0, 1, 3])
def test_the_quarters_and_nine_months_figures_are_read_wherever_the_columns_are(extra):
    document = _document(_widened(ROWS, extra))
    quarter = resolve_table(document, SHIPMENTS, date(2026, 9, 30), "quarter")
    assert (quarter.status, quarter.value) == (ONE, 67.1e6)
    assert resolve_table(document, SHIPMENTS, date(2025, 9, 30), "quarter").value == 57.9e6
    assert resolve_table(document, SHIPMENTS, date(2026, 9, 30), "ytd").value == 172.6e6
    assert resolve_table(document, ASP, date(2026, 9, 30), "quarter").value == 22.41
    assert resolve_table(document, ASP, date(2026, 9, 30), "ytd").value == 22.85


def test_the_percent_change_columns_get_no_date():
    document = _document(ROWS)
    assert resolve_table(document, SHIPMENTS, date(2026, 12, 31), "quarter").status == NONE


@pytest.mark.parametrize("label, cells", [
    ("($ in millions, except per share)", ["Quarter Ended September 30,", "$2,369"]),  # a figure beside the caption: a row of figures
    ("Revenues", ["Quarter Ended September 30,", ""]),  # not a scale label
])
def test_other_rows_stay_data_rows(label, cells):
    table = Table("T", "", [[label, "", *cells], ["Net revenues", "", "1", "2", "3"]])
    assert _first_data_row(table) == 0
