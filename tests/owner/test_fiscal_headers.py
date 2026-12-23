"""Release columns headed by fiscal quarter, with no date (owner/fiscal_headers.py). Rows and headers are copied from
NetApp's Q2 fiscal 2027 release (2026-12-01), reconciliation of net revenues to billings."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.fiscal_headers import fiscal_label, header_label
from kpi_extractor.owner.resolve import NONE, ONE, resolve_table
from kpi_extractor.owner.sources import TableSource

TITLE = "RECONCILIATION OF NET REVENUES TO BILLINGS ($ in millions)"
BILLINGS = Table("T16", "NETAPP, INC. CONDENSED CONSOLIDATED STATEMENTS OF CASH FLOWS", [
    [TITLE, "", "", ""],
    ["", "Q2 FY'27", "Q2 FY'26", "Q1 FY'27"],
    ["Net revenues", "$ 1,800", "$ 1,705", "$ 1,646"],
    ["Change in deferred revenue", "117", "106", "(118)"],
    ["Billings", "$ 1,917", "$ 1,811", "$ 1,528"],
])
SOURCE = TableSource(anchor=r"RECONCILIATION\ OF\ NET\ REVENUES\ TO\ BILLINGS", row="Billings", scale=1_000_000)
STORED = [{"fiscal_year": "2026", "fiscal_period": "Q4", "period_end": "2026-04-24"},
          {"fiscal_year": "2026", "fiscal_period": "FY", "period_end": "2026-04-24"},
          {"fiscal_year": "2026", "fiscal_period": "Q2", "period_end": "2025-10-24"}]


@pytest.mark.parametrize("text, label", [
    ("Q2 FY'27", ("2027", "Q2")), ("Q1'FY22", ("2022", "Q1")), ("Q4 FY'16", ("2016", "Q4")), ("Q3 FY 2025", ("2025", "Q3")),
    ("FY26 Q4", ("2026", "Q4")), ("FY 2016", ("2016", "FY")), ("FY'26", ("2026", "FY")),
    ("Q2 FY27 Q2 FY26", None), ("Three Months Ended", None), ("Non-GAAP Results", None)])
def test_a_header_names_one_fiscal_period_or_none(text, label):
    assert header_label(text) == label


def test_the_label_comes_from_the_stored_calendar_or_the_year_after_it():
    assert fiscal_label(date(2025, 10, 24), "quarter", STORED) == ("2026", "Q2")
    # FY2027 has 53 weeks, its first quarter 14: Q1 ends 2026-07-31, Q2 2026-10-30, the year 2027-04-30.
    assert fiscal_label(date(2026, 7, 31), "quarter", STORED) == ("2027", "Q1")
    assert fiscal_label(date(2026, 10, 30), "quarter", STORED) == ("2027", "Q2")
    assert fiscal_label(date(2027, 4, 30), "fy", STORED) == ("2027", "FY")
    # At 10-K time the year's FY row is not stored yet, its Q4 (from the release) is: the year's label still comes.
    assert fiscal_label(date(2026, 4, 24), "fy", [STORED[0]]) == ("2026", "FY")
    assert fiscal_label(date(2026, 10, 30), "ytd", STORED) is None and fiscal_label(date(2026, 10, 30), "quarter", []) is None


def _document() -> Document:
    return Document(source_url="x", tables={"T16": BILLINGS})


def test_the_column_naming_the_periods_own_label_is_read():
    found = resolve_table(_document(), SOURCE, date(2026, 10, 30), "quarter", label=("2027", "Q2"))
    assert found.status == ONE and found.value == 1_917_000_000
    assert resolve_table(_document(), SOURCE, date(2025, 10, 24), "quarter", label=("2026", "Q2")).value == 1_811_000_000


def test_without_a_label_or_with_one_no_header_names_nothing_is_read():
    assert resolve_table(_document(), SOURCE, date(2026, 10, 30), "quarter").status == NONE
    assert resolve_table(_document(), SOURCE, date(2027, 1, 29), "quarter", label=("2027", "Q3")).status == NONE


def test_dated_headers_keep_precedence_over_a_label():
    dated = Table("T1", TITLE, [[TITLE, "", ""], ["", "Three Months Ended October 30, 2026", "Three Months Ended October 24, 2025"],
                                ["Billings", "$ 1,917", "$ 1,811"]])
    found = resolve_table(Document(source_url="x", tables={"T1": dated}), SOURCE, date(2026, 10, 30), "quarter",
                          label=("2026", "Q2"))
    assert found.value == 1_917_000_000


def test_a_year_to_date_column_ending_on_the_years_end_is_the_year():
    # Steel Dynamics' Q4 2025 release, supplemental information: "Fourth Quarter" and "Year to Date" over 2025 | 2024.
    table = Table("A_T4", "SUPPLEMENTAL INFORMATION", [
        ["", "Fourth Quarter", "", "Year to Date", ""],
        ["", "2025", "2024", "2025", "2024"],
        ["Steel", "$ 3,051,553", "$ 2,909,064", "$ 13,071,281", "$ 13,153,066"],
    ])
    table.period_end = date(2025, 12, 31)
    source = TableSource(anchor=r"SUPPLEMENTAL\ INFORMATION", row="Steel", scale=1_000)
    document = Document(source_url="x", tables={"A_T4": table})
    assert resolve_table(document, source, date(2025, 12, 31), "fy").value == 13_071_281_000
    assert resolve_table(document, source, date(2025, 12, 31), "quarter").value == 3_051_553_000
