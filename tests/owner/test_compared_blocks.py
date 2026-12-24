"""Otis's release, July 2026: the components of the change in net sales for the quarter, then for the half, in one table whose
columns carry no date; the period is in the caption over each block, the first one sometimes before the table."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import NONE, ONE, resolve_table
from kpi_extractor.owner.sources import TableSource

QUARTER = "Quarter Ended June 30, 2026 Compared with Quarter Ended June 30, 2025"
HALF = "Six Months Ended June 30, 2026 Compared with Six Months Ended June 30, 2025"
HEAD = [["", "Factors Contributing to Total % Change in Net Sales", "", ""], ["", "Organic", "FX Translation", "Total"]]
FIRST = [*HEAD, ["New Equipment", "(1)%", "2%", "1%"], ["Service", "9%", "2%", "11%"]]
SECOND = [["", HALF, "", ""], *HEAD, ["New Equipment", "(3)%", "3%", "—%"], ["Service", "7%", "4%", "11%"]]
TITLE = "Components of Changes in Net Sales"


def read(rows, row="Service", context=TITLE, end=date(2026, 6, 30), duration="quarter", header="Organic"):
    document = Document("https://www.sec.gov/x.htm", tables={"T1": Table("T1", context, rows)})
    return resolve_table(document, TableSource(anchor=TITLE, row=row, unit="percent", column_header=header), end, duration)


@pytest.mark.parametrize("rows, context", [
    ([["", QUARTER, "", ""], *FIRST, *SECOND], TITLE),          # both captions in the table
    ([*FIRST, *SECOND], f"{TITLE} {QUARTER}"),                  # the first caption before it
    (FIRST, f"{TITLE} {QUARTER}")])                             # a first quarter's: one block, its caption before it
def test_the_quarters_block_is_read_by_its_caption(rows, context):
    assert (read(rows, context=context).status, read(rows, context=context).value) == (ONE, 9.0)
    assert read(rows, "New Equipment", context).value == -1.0


def test_the_half_is_read_from_its_own_block():
    assert read([*FIRST, *SECOND], context=f"{TITLE} {QUARTER}", duration="ytd").value == 7.0


def test_another_period_reads_nothing():
    rows, context = [*FIRST, *SECOND], f"{TITLE} {QUARTER}"
    assert read(rows, context=context, end=date(2025, 6, 30)).status == NONE  # the compared quarter's change is not here
    assert read(rows, context=context, end=date(2026, 9, 30)).status == NONE
    assert read(rows, context=context, duration="fy").status == NONE


def test_a_first_block_without_a_caption_or_a_shared_header_reads_nothing():
    assert read([*FIRST, *SECOND]).status == NONE
    assert read(FIRST).status == NONE
    assert read([*FIRST, *SECOND], context=f"{TITLE} {QUARTER}", header="Organic|Total").status == NONE
