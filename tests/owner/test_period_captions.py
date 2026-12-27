"""Xylem's releases, 2026: segments under "Nine Months Ended September 30", then under "Quarter Ended September 30", in columns
headed by years alone; a blank column moves the organic growth column from one release to the next."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.period_captions import captioned_columns
from kpi_extractor.owner.resolve import NONE, ONE, _dates, _duration, resolve_table
from kpi_extractor.owner.sources import TableSource

TITLE = "Reported vs. Organic Orders ($ Millions)"
ORGANIC, BOOK = r"% ?Change ?Adj", "Book-to-Bill"
HEAD = [["", "(As Reported - GAAP)", "", "", "", "", "(As Adjusted - Organic)", ""],
        ["", "Orders", "Orders", "% Change 2026 v. 2025", "", "Book-to-Bill", "FX Impact", "% ChangeAdj. 2026 v. 2025"],
        ["", "2026", "2025", "", "", "", "", ""]]
NINE = [["Nine Months Ended September 30", *[""] * 7], ["Applied Water", "1,552", "1,419", "9%", "", "108%", "(20)", "9%"]]
QUARTER = [["Quarter Ended September 30", *[""] * 7], ["Applied Water", "502", "445", "13%", "", "103%", "—", "15%"]]
TABLE = [*HEAD, *NINE, *QUARTER]
NOW, AGO = date(2026, 9, 30), date(2025, 9, 30)


def read(rows=TABLE, header=ORGANIC, end=NOW, duration="quarter", unit="percent"):
    document = Document("https://www.sec.gov/x.htm", tables={"T1": Table("T1", TITLE, rows)})
    source = TableSource(anchor=r"Organic\ Orders", row="Applied Water", unit=unit, column_header=header,
                         scale=1e6 if unit == "amount" else 1.0)
    return resolve_table(document, source, end, duration)


def without_the_blank_column(rows):
    return [row[:4] + row[5:] for row in rows]


@pytest.mark.parametrize("rows", [TABLE, without_the_blank_column(TABLE)])
def test_a_percent_column_is_found_by_its_header_wherever_it_stands(rows):
    assert (read(rows).status, read(rows).value) == (ONE, 15.0)
    assert read(rows, BOOK).value == 103.0
    assert read(rows, duration="ytd").value == 9.0


def test_an_amount_is_read_from_the_column_of_its_year():
    assert read(header="Orders", unit="amount").value == 502e6
    assert read(header=None, unit="amount").value == 502e6
    assert read(header=None, unit="amount", end=AGO).value == 445e6
    assert read(header=None, unit="amount", duration="ytd").value == 1552e6


def test_the_year_is_read_from_the_fourth_quarters_release():
    rows = [*HEAD, ["Year Ended December 31", *[""] * 7], NINE[1], ["Quarter Ended December 31", *[""] * 7], QUARTER[1]]
    assert read(rows, end=date(2026, 12, 31), duration="fy").value == 9.0
    assert read(rows, end=date(2026, 12, 31)).value == 15.0


def test_another_period_reads_nothing():
    assert read(end=AGO).status == NONE  # the change to 2026 is never last year's
    assert read(end=date(2026, 6, 30)).status == NONE
    assert read(duration="fy").status == NONE


def test_an_earlier_quarter_in_the_same_table_keeps_its_own_block():
    rows = [*TABLE, ["Quarter Ended June 30", *[""] * 7], ["Applied Water", "538", "488", "10%", "", "107%", "(5)", "9%"]]
    assert read(rows).value == 15.0
    assert read(rows, end=date(2026, 6, 30)).value == 9.0


def test_an_open_column_or_a_table_without_captions_or_years_reads_nothing():
    assert read(header="% Change").status == NONE  # reported and organic
    assert read(HEAD + [NINE[1]]).status == NONE
    assert read([*HEAD[:2], *QUARTER]).status == NONE
    assert read(header=None).status == NONE  # the year's own column holds the orders, not a percent


def test_a_caption_comparing_two_periods_is_not_a_period_caption():
    caption = "Quarter Ended September 30, 2026 and Quarter Ended September 30, 2025"
    table = Table("T1", TITLE, [*HEAD, [caption, *[""] * 7], QUARTER[1]])
    source = TableSource(anchor="x", row="Applied Water", unit="percent", column_header=ORGANIC)
    assert captioned_columns(table, 4, NOW, "quarter", source, 4, _dates, _duration) == []


def test_a_printed_dash_waits_for_the_owner():
    found = read([*HEAD, *NINE, QUARTER[0], [*QUARTER[1][:7], "—"]])
    assert (found.status, found.basis) == (NONE, False)  # one line's gap: the other lines of its group are still read
    assert read(end=AGO).basis  # no block for the period at all: the layout, or the wrong filing


# McCormick's segment note (10-Q for August 31, 2025, and 10-K for 2025): the rows name the period, the columns the segments.
INCOME = "Operating income excluding special charges"
SEGMENTS = [["", "Consumer", "Flavor Solutions", "Total"], ["", "", "(in millions)", ""],
            ["Three months ended August 31, 2025", "", "", ""], [INCOME, "$193.8", "$99.8", "$293.6"],
            ["Three months ended August 31, 2024", "", "", ""], [INCOME, "$186.8", "$101.6", "$288.4"],
            ["Nine months ended August 31, 2025", "", "", ""], [INCOME, "$504.1", "$273.3", "$777.4"],
            ["", "Nine months ended August 31, 2024", "", ""], [INCOME, "$512.4", "$249.6", "$762.0"]]
YEARS = [["(millions)", "Consumer", "Flavor Solutions", "Total"], ["2025", "", "", ""], [INCOME, "$734.9", "$359.1", "$1,094.0"],
         ["2024", "", "", ""], [INCOME, "$740.3", "$329.5", "$1,069.8"]]


def segment(header="^Total$", end=date(2025, 8, 31), duration="quarter", rows=SEGMENTS, annual=False, label=None):
    document = Document("https://www.sec.gov/x.htm", tables={"T1": Table("T1", "reconciliation of operating income", rows)})
    document.set_period(end, annual=annual)
    source = TableSource(anchor="reconciliation of operating income", row=INCOME, column_header=header, scale=1e6)
    return resolve_table(document, source, end, duration, label=label)


@pytest.mark.parametrize("header, duration, end, value", [
    ("^Total$", "quarter", date(2025, 8, 31), 293.6e6), ("^Total$", "ytd", date(2025, 8, 31), 777.4e6),
    ("^Consumer$", "quarter", date(2024, 8, 31), 186.8e6), ("^Flavor Solutions", "ytd", date(2024, 8, 31), 249.6e6)])
def test_the_period_row_over_a_line_dates_its_segment_columns(header, duration, end, value):
    assert (segment(header, end, duration).status, segment(header, end, duration).value) == (ONE, value)


def test_a_period_no_row_names_is_not_read_from_another():
    assert segment(end=date(2025, 5, 31)).status == NONE
    assert segment(duration="fy").status == NONE
    assert segment("Consumer|Total").status != ONE        # two columns answer


def test_an_annual_reports_year_rows():
    year = dict(rows=YEARS, end=date(2025, 11, 30), duration="fy")
    assert segment(**year, annual=True, label=("2025", "FY")).value == 1094e6
    assert segment(**year, annual=True, label=("2023", "FY")).status == NONE
    assert segment(**year, annual=False, label=("2025", "FY")).status == NONE
