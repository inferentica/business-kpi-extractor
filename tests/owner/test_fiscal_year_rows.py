"""Columns headed by a fiscal year over a quarter (owner/fiscal_year_rows.py), and a bare "In millions" beside dated captions."""
from __future__ import annotations

from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import NONE, ONE, _first_data_row, resolve_table
from kpi_extractor.owner.sources import TableSource


def _document(rows, context=""):
    return Document("https://www.sec.gov/x.htm", tables={"T0": Table("T0", context, rows)})


# STERIS, 8-K 0001628280-26-033580 (Q4 FY2026): the dates stand only in the label cell; a blank column in some releases.
STERIS_Q4 = [
    ["Unaudited Supplemental Financial Data", "", "", "", "", "", ""],
    ["", "Fourth Quarter Fiscal 2026", "", "", "", "", ""],
    ["For the Periods Ending March 31, 2026 and 2025", "", "", "", "", "", ""],
    ["", "FY 2026", "", "FY 2025", "FY 2026", "", "FY 2025"],
    ["Total Company Revenues", "Q4", "", "Q4", "YTD", "", "YTD"],
    ["Service", "743.1", "", "679.5", "2,875.8", "", "2,587.9"],
    ["Segment Data", "FY 2026", "", "FY 2025", "FY 2026", "", "FY 2025"],
    ["", "Q4", "", "Q4", "YTD", "", "YTD"],
    ["Healthcare", "", "", "", "", "", ""],
    ["Segment Operating Income", "$283.2", "", "$279.7", "$1,036.4", "", "$971.5"],
    ["Other Data", "FY 2026", "", "FY 2025", "", "", ""],
    ["", "Q4", "", "Q4", "", "", ""],
    ["Healthcare Backlog", "$392.1", "", "$349.5", "", "", ""],
]
END, BEFORE = date(2026, 3, 31), date(2025, 3, 31)


def _steris(row, label, duration="quarter", end=END, rows=STERIS_Q4, **source):
    return resolve_table(_document(rows), TableSource(anchor="Supplemental Financial Data", row=row, scale=1e6, **source),
                         end, duration, label=label)


@pytest.mark.parametrize("row, label, duration, end, value", [
    ("Service", ("2026", "Q4"), "quarter", END, 743.1e6),
    ("Service", ("2025", "Q4"), "quarter", BEFORE, 679.5e6),
    ("Service", ("2026", "FY"), "fy", END, 2_875.8e6),
    ("Service", ("2025", "FY"), "fy", BEFORE, 2_587.9e6),
    ("Segment Operating Income", ("2026", "Q4"), "quarter", END, 283.2e6),
    ("Segment Operating Income", ("2026", "FY"), "fy", END, 1_036.4e6),
])
def test_a_column_is_the_period_its_fiscal_year_and_quarter_name(row, label, duration, end, value):
    found = _steris(row, label, duration, end)
    assert (found.status, found.value) == (ONE, pytest.approx(value))


def test_a_balance_at_the_year_end_stands_under_the_fourth_quarter():
    assert _steris("Healthcare Backlog", ("2026", "FY"), "fy", instant=True).value == pytest.approx(392.1e6)


def test_year_to_date_is_the_year_only_beside_a_fourth_quarter():
    rows = [[cell.replace("Q4", "Q2") for cell in row] for row in STERIS_Q4]
    assert _steris("Service", ("2026", "FY"), "fy", rows=rows).status == NONE
    assert _steris("Service", ("2026", "Q2"), rows=rows).value == pytest.approx(743.1e6)


def test_a_period_the_header_does_not_name_is_not_read():
    assert _steris("Service", ("2024", "Q4"), end=date(2024, 3, 31)).status == NONE


def test_without_a_fiscal_label_neither_year_is_taken():
    assert _steris("Service", None).status != ONE


def test_an_incomplete_pair_of_rows_is_no_such_header():
    rows = [list(row) for row in STERIS_Q4[:6]]
    rows[4][3] = ""  # a fiscal year over no quarter
    assert _steris("Service", ("2026", "Q4"), rows=rows).status != ONE


# Broadridge, 8-K 0001383312-26-000022 (Q4 FY2026): "June 30," beside a bare "In millions" is a caption, not a figure.
BROADRIDGE = [
    ["In millions", "Three Months Ended June 30,", "", "", "Twelve Months Ended June 30,", "", ""],
    ["", "2026", "2025", "Change", "2026", "2025", "Change"],
    ["Closed sales (a)", "$158.3", "$113.5", "39%", "$305.1", "$287.9", "6%"],
    ["Equity positions", "17%", "18%", "", "16%", "16%", ""],
]


@pytest.mark.parametrize("duration, end, sales, positions", [
    ("quarter", date(2026, 6, 30), 158.3e6, 17), ("quarter", date(2025, 6, 30), 113.5e6, 18), ("fy", date(2026, 6, 30), 305.1e6, 16)])
def test_a_bare_scale_beside_day_captions_heads_the_columns(duration, end, sales, positions):
    document = _document(BROADRIDGE, "Select Operating Metrics")
    amount = TableSource(anchor="Select Operating Metrics", row="Closed sales", scale=1e6)
    percent = TableSource(anchor="Select Operating Metrics", row="Equity positions", unit="percent")
    assert resolve_table(document, amount, end, duration).value == pytest.approx(sales)
    assert resolve_table(document, percent, end, duration).value == positions


def test_a_bare_scale_beside_figures_is_still_a_data_row():
    assert _first_data_row(Table("T0", "", [["", "2026", "2025"], ["In millions", "158.3", "113.5"]])) == 1
