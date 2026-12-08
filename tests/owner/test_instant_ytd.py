"""A balance read from a table that prints only year-to-date columns (owner/resolve.py). Rows copied from Dollar General's
Q3 fiscal 2026 results release (8-K 0001104659-26-134075, "Selected Additional Information", Store Activity)."""
from datetime import date

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import ONE, resolve_table
from kpi_extractor.owner.sources import TableSource

CONTEXT = ("me (In thousands, except per share amounts) (Unaudited) DOLLAR GENERAL CORPORATION AND SUBSIDIARIES Consolidated "
           "Statements of Cash Flows (In thousands) (Unaudited) DOLLAR GENERAL CORPORATION AND SUBSIDIARIES Selected Additional "
           "Information (Unaudited) Sales by Category (in thousands) Store Activity")
DG_STORES = Table("T23", CONTEXT, [
    ["", "For the 39 Weeks Ended", ""],
    ["", "October 30, 2026", "October 31, 2025"],
    ["Beginning store count", "20,893", "20,594"],
    ["New store openings", "422", "556"],
    ["Store closings", "(95)", "(249)"],
    ["Net new stores", "327", "307"],
    ["Ending store count", "21,220", "20,901"],
    ["Total selling square footage (000's)", "162,577", "158,907"],
    ["Growth rate (square footage)", "2.3%", "1.8%"],
])


def _doc():
    document = Document(source_url="https://www.sec.gov/x", tables={DG_STORES.id: DG_STORES}, order=[DG_STORES.id])
    document.set_period(date(2026, 10, 30))
    return document


def test_a_balance_in_a_year_to_date_column_is_read_at_the_quarters_end():
    stores = TableSource(anchor="Store Activity", row="Ending store count", scale=1.0, instant=True, unit="count")
    got = resolve_table(_doc(), stores, date(2026, 10, 30), "quarter")
    assert (got.status, got.value, got.locator["col"]) == (ONE, 21220.0, 1)
    footage = TableSource(anchor="Store Activity", row=r"Total selling square footage \(000.s\)", scale=1e3, instant=True, unit="count")
    assert resolve_table(_doc(), footage, date(2026, 10, 30), "quarter").value == 162_577_000.0


def test_a_flow_in_a_year_to_date_column_is_still_not_a_quarter():
    openings = TableSource(anchor="Store Activity", row="New store openings", scale=1.0, unit="count")
    assert resolve_table(_doc(), openings, date(2026, 10, 30), "quarter").value is None
