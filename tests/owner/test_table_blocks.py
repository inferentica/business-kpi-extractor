"""Arch Capital's supplement, October 2026: written, then earned premiums by line of business in one table, each block
under a centred caption with the same sections and row names."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import NONE, ONE, resolve_table
from kpi_extractor.owner.sources import TableSource

ROWS = [["(U.S. Dollars in millions)", "Three Months Ended", ""],
        ["", "September 30,", "June 30,"],
        ["", "2026", "2026"],
        ["", "Net Premiums Written by Line of Business", ""],
        ["North America", "", ""],
        ["Property", "$303", "$362"],
        ["Total North America", "$303", "$362"],
        ["International", "", ""],
        ["Property", "$314", "$280"],
        ["Total", "$617", "$642"],
        ["", "Net Premiums Earned by Line of Business", ""],
        ["North America", "", ""],
        ["Property", "$333", "$334"],
        ["Total North America", "$333", "$334"],
        ["International", "", ""],
        ["Property", "$329", "$277"],
        ["Total", "$662", "$611"]]
WRITTEN, EARNED = (f"Net Premiums {word} by Line of Business" for word in ("Written", "Earned"))


def read(rows=ROWS, **source):
    document = Document("https://www.sec.gov/x.htm", tables={"T1": Table("T1", "Insurance Segment", rows)})
    return resolve_table(document, TableSource(anchor="Insurance Segment", scale=1e6, **source), date(2026, 9, 30), "quarter")


@pytest.mark.parametrize("block, section, row, value", [
    (WRITTEN, "North America", "Property", 303e6), (WRITTEN, "International", "Property", 314e6),
    (EARNED, "North America", "Property", 333e6), (EARNED, "International", "Property", 329e6),
    (WRITTEN, None, "Total", 617e6), (EARNED, None, "Total", 662e6)])
def test_each_block_is_read_by_its_caption(block, section, row, value):
    found = read(block=block, section=section, row=row)
    assert (found.status, found.value) == (ONE, value)


def test_a_caption_in_the_label_column_opens_its_block_too():
    rows = [[WRITTEN, "", ""] if row[1] == WRITTEN else row for row in ROWS]
    assert read(rows, block=WRITTEN, section="International", row="Property").value == 314e6
    assert read(rows, block=WRITTEN, row="Total").value == 617e6
    assert read(rows, block=EARNED, row="Total").value == 662e6


def test_a_missing_or_repeated_caption_reads_nothing():
    assert read(block="Net Premiums Ceded", row="Total").status == NONE
    assert read([*ROWS, ["", EARNED, ""], ["Total", "$1", "$2"]], block=EARNED, row="Total").status == NONE


def test_a_section_only_in_another_block_is_not_read():
    assert read([row for row in ROWS[:11]] + [["Total", "$662", "$611"]], block=EARNED, section="International",
                row="Property").status == NONE


def test_a_source_without_a_block_is_stored_as_before():
    source = TableSource(anchor="x", section="International", row="Property")
    assert "block" not in source.model_dump(mode="json")
    assert read(section="International", row="Property").value == 314e6
