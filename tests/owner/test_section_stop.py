"""A section of a release table ends at the next heading row, with a colon or without, in the owner-locked refresh's table
reader (owner/resolve.py). Martin Marietta's 2026 earnings releases head each block "Revenues", "Earnings (Loss) from
operations" and "Gross profit (loss)" with no colon, so a section ran to the end of the table and "East Group" or
"Aggregates" matched under every heading ("many"). The rows are those releases' (8-K exhibits of 2026-07-30 and 2026-11-04);
the Elevance (10-Q membership table) and Disney (10-Q fair value table) rows show the same rule on other issuers' tables."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import MANY, NONE, ONE, _heading_row, _rows, resolve_table
from kpi_extractor.owner.sources import TableSource

HEAD = [['', 'MARTIN MARIETTA MATERIALS, INC.', '', '', ''], ['', 'Unaudited {title}', '', '', ''],
        ['', '(Continuing Operations Only)', '', '', ''], ['', 'Three Months Ended', '', '{ytd} Months Ended', ''],
        ['', '{month},', '', '{month},', ''], ['(in millions)', '2026', '2025', '2026', '2025']]

Q2_SEGMENTS = [[c.format(title='Reportable Segment* Financial Highlights', ytd='Six', month='June 30') for c in row] for row in HEAD] + [
    ['Revenues', '', '', '', ''], ['East Group', '$972', '$878', '$1,807', '$1,636'], ['West Group', '823', '641', '1,208', '958'],
    ['Total Building Materials business', '1,795', '1,519', '3,015', '2,594'], ['Specialties', '152', '90', '294', '177'],
    ['Total', '$1,947', '$1,609', '$3,309', '$2,771'],
    ['Earnings (Loss) from operations', '', '', '', ''], ['East Group', '$295', '$302', '$525', '$539'],
    ['West Group', '81', '92', '38', '50'], ['Total Building Materials business', '376', '394', '563', '589'],
    ['Specialties', '42', '31', '77', '64'], ['Total reportable segments', '418', '425', '640', '653'],
    ['Corporate', '(46)', '(12)', '(107)', '(62)'], ['Earnings from operations', '372', '413', '533', '591'],
]
Q3_PRODUCTS = [[c.format(title='Product Line Financial Highlights', ytd='Nine', month='September 30') for c in row] for row in HEAD] + [
    ['Revenues', '', '', '', ''], ['Building Materials', '', '', '', ''], ['Aggregates', '$1,662', '$1,458', '$4,337', '$3,780'],
    ['Other Building Materials', '399', '351', '819', '744'], ['Less: Interproduct sales', '(54)', '(94)', '(134)', '(216)'],
    ['Total Building Materials business', '2,007', '1,715', '5,022', '4,308'], ['Specialties', '362', '131', '656', '309'],
    ['Total', '$2,369', '$1,846', '$5,678', '$4,617'],
    ['Gross profit (loss)', '', '', '', ''], ['Building Materials', '', '', '', ''], ['Aggregates', '$512', '$531', '$1,217', '$1,257'],
    ['Other Building Materials', '63', '54', '82', '75'], ['Total Building Materials business', '575', '585', '1,299', '1,332'],
    ['Specialties', '88', '34', '182', '108'], ['Corporate', '(12)', '(8)', '(25)', '(18)'], ['Total', '$651', '$611', '$1,456', '$1,422'],
    ['Depreciation, Depletion and Amortization*', '', '', '', ''], ['Building Materials', '', '', '', ''],
    ['Aggregates', '$179', '$124', '$477', '$361'], ['Other Building Materials', '14', '10', '38', '30'],
]
ELV = [['', 'September 30', ''], ['', '2026', '2025'], ['Medical Membership (in thousands)', '', ''],
       ['Individual', '1,348', '1,354'], ['Employer Group Risk-Based', '3,366', '3,616'], ['Total Medical Membership', '44,882', '45,369'],
       ['Other Membership (in thousands)', '', ''], ['Dental Members', '7,445', '7,364'], ['Vision Members', '11,895', '10,842'],
       ['Other Metrics (in millions)', '', ''], ['CarelonRx Quarterly Adjusted Scripts', '82.6', '85.0'], ['Total Medical Membership', '9', '9']]
DIS = [['Fair Value Measurement at September 28, 2024', '', '', '', ''], ['', 'Level 1', 'Level 2', 'Level 3', 'Total'],
       ['Assets', '', '', '', ''], ['Investments', '$94', '—', '—', '$94'], ['Derivatives', '', '', '', ''],
       ['Foreign exchange', '—', '569', '—', '569'], ['Other', '—', '18', '—', '18'],
       ['Liabilities', '', '', '', ''], ['Derivatives', '', '', '', ''], ['Interest rate', '—', '(983)', '—', '(983)'],
       ['Foreign exchange', '—', '(588)', '—', '(588)'], ['Other', '—', '(8)', '—', '(8)']]


def _document(rows, context):
    table = Table("T0", context, rows)
    return Document(source_url="https://www.sec.gov/x.htm", tables={"T0": table}, order=["T0"])


def _read(rows, section, row, end, duration, context="Segment Highlights", **more):
    source = TableSource(anchor="Highlights", section=section, row=row, scale=1e6, **more)
    return resolve_table(_document(rows, context), source, end, duration)


@pytest.mark.parametrize("section, expected", [("Revenues", 972e6), (r"Earnings \(Loss\) from operations", 295e6)])
def test_mlm_q2_segment_lines_read_under_their_own_heading(section, expected):
    found = _read(Q2_SEGMENTS, section, "East Group", date(2026, 6, 30), "quarter")
    assert (found.status, found.value) == (ONE, expected)


def test_mlm_q2_without_a_section_east_group_is_many():
    assert _read(Q2_SEGMENTS, None, "East Group", date(2026, 6, 30), "quarter").status == MANY


def test_mlm_q2_the_section_stops_at_the_next_heading_not_the_table_end():
    source = TableSource(anchor="Highlights", section="Revenues", row="West Group", scale=1e6)
    assert [Q2_SEGMENTS[i][0] for i in _rows(Table("T0", "", Q2_SEGMENTS), source)] == ["West Group"]
    assert len(_rows(Table("T0", "", Q2_SEGMENTS), source)) == 1


@pytest.mark.parametrize("section, row, expected", [
    ("Revenues", "Aggregates", 1662e6), ("Revenues", "Other Building Materials", 399e6),
    (r"Gross profit \(loss\)", "Aggregates", 512e6), (r"Gross profit \(loss\)", "Other Building Materials", 63e6),
    (r"Depreciation, Depletion and Amortization\*?", "Aggregates", 179e6)])
def test_mlm_q3_product_lines_read_under_their_own_heading(section, row, expected):
    found = _read(Q3_PRODUCTS, section, row, date(2026, 9, 30), "quarter", context="Product Line Highlights")
    assert (found.status, found.value) == (ONE, expected)


def test_mlm_q3_nine_months_read_under_the_heading_too():
    found = _read(Q3_PRODUCTS, r"Gross profit \(loss\)", "Aggregates", date(2026, 9, 30), "ytd", context="Product Line Highlights")
    assert (found.status, found.value) == (ONE, 1217e6)


def test_the_last_block_runs_to_the_table_end():
    found = _read(Q3_PRODUCTS, r"Depreciation, Depletion and Amortization\*?", "Other Building Materials", date(2026, 9, 30),
                  "quarter", context="Product Line Highlights")
    assert (found.status, found.value) == (ONE, 14e6)


def test_elevance_a_membership_block_ends_at_the_next_block():
    # "Total Medical Membership" is printed again after the last block: only the first block's own row reads.
    source = TableSource(anchor="Membership", section=r"Medical Membership \(in thousands\)", row="Total Medical Membership", scale=1e3)
    found = resolve_table(_document(ELV, "Membership"), source, date(2026, 9, 30), "quarter")
    assert (found.status, found.value) == (ONE, 44_882e3)
    other = TableSource(anchor="Membership", section=r"Other Membership \(in thousands\)", row="Total Medical Membership", scale=1e3)
    assert resolve_table(_document(ELV, "Membership"), other, date(2026, 9, 30), "quarter").status == NONE


def test_disney_a_nested_heading_ends_the_block_and_a_dash_row_does_not():
    # "Derivatives" repeats under Assets and Liabilities; the dash cells of "Other" and the "$" cell of "Investments" are figures.
    source = TableSource(anchor="Fair Value", section="Derivatives", row="Other", column=4)
    found = resolve_table(_document(DIS, "Fair Value"), source, date(2024, 9, 28), "quarter")
    assert (found.status, found.value) == (ONE, 18.0)
    assert _rows(Table("T0", "", DIS), TableSource(anchor="x", section="Assets", row="Investments")) == [3]
    assert _rows(Table("T0", "", DIS), TableSource(anchor="x", section="Assets", row="Other")) == []
    assert _rows(Table("T0", "", DIS), TableSource(anchor="x", section="Derivatives", row="Other")) == [6]


@pytest.mark.parametrize("row, heading", [
    (['Earnings (Loss) from operations', '', '', '', ''], True), (['Other', '$', '', ''], True), (['Gross margin', '25.1%', '24.0%'], False),
    (['Specialties', '—', '—'], False), (['East Group', 'n/a', 'NM'], False), (['', '', '', ''], False), (['', '12'], False),
    (['Total', '$1,947', '$1,609'], False), (['Operating income:', '(1)', '2'], False), (['Operating income:', '', ''], True),
    (['Earnings before taxes:(a)', '', ''], True), (['Segment'], True)])
def test_what_counts_as_a_heading_row(row, heading):
    assert _heading_row(row) is heading


def test_a_blank_spacer_row_and_a_percent_row_do_not_end_a_section():
    rows = [['', '2026'], ['Revenues', ''], ['East', '10'], ['', ''], ['Growth', '5%'], ['Specialties', '—'], ['West', '4'], ['Costs', ''], ['West', '9']]
    table = Table("T0", "", rows)
    assert _rows(table, TableSource(anchor="x", section="Revenues", row="West")) == [6]


def test_a_section_opens_at_its_heading_when_its_label_is_also_a_line():
    # HEICO's Q4 fiscal 2026 release: "Net sales" is the statement's first line and the heading of its segment information.
    from datetime import date as _date
    from kpi_extractor.documents.document import Document as _Document, Table as _Table
    from kpi_extractor.owner.resolve import resolve_table as _resolve
    from kpi_extractor.owner.sources import TableSource as _Source
    table = _Table("T0", "HEICO CORPORATION Condensed Consolidated Statements of Operations", [
        ["", "Three Months Ended October 31,", "", ""], ["", "2026", "", "2025"],
        ["Net sales", "$1,459,144", "", "$1,209,411"], ["Cost of sales", "862,207", "", "731,102"],
        ["Operating income", "376,949", "", "279,022"],
        ["Operating segment and corporate and other information:", "", "", ""],
        ["Net sales:", "", "", ""], ["Flight Support Group", "$952,806", "", "$834,372"],
        ["Electronic Technologies Group", "520,953", "", "384,775"], ["Intersegment sales", "(14,615)", "", "(9,736)"],
        ["", "$1,459,144", "", "$1,209,411"],
        ["Operating income:", "", "", ""], ["Flight Support Group", "$237,269", "", "$200,973"],
    ])
    document = _Document(source_url="x", tables={"T0": table})
    source = _Source(anchor=r"Condensed\ Consolidated\ Statements\ of\ Operations", row=r"Flight\ Support\ Group",
                     section=r"Net\ sales:?", scale=1_000)
    assert _resolve(document, source, _date(2026, 10, 31), "quarter").value == 952_806_000
    income = _Source(anchor=source.anchor, row=source.row, section=r"Operating\ income:?", scale=1_000)
    assert _resolve(document, income, _date(2026, 10, 31), "quarter").value == 237_269_000
