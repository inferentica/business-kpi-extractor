"""A balance column headed "As of <date>" beside a scale label (owner/resolve.py). The fixture is FactSet's organic ASV
table from its Q3 fiscal 2026 release (8-K 0001628280-26-046338): "(In millions) | As of May 31, 2026" was taken for the
first row of figures, so its one column had no date and ASV, organic ASV and its growth were never read."""
import gzip
from datetime import date
from pathlib import Path

from kpi_extractor.documents.document import parse_document
from kpi_extractor.owner.resolve import NONE, ONE, _dated_header_row, resolve_table
from kpi_extractor.owner.sources import TableSource

FIXTURES = Path(__file__).parent / "fixtures"
ANCHOR = "calculation of organic ASV"


def _doc():
    name = "fds_q3_fy2026_8k_organic_asv.htm.gz"
    document = parse_document(gzip.open(FIXTURES / name, "rt").read(), f"https://www.sec.gov/{name}")
    document.set_period(date(2026, 5, 31))
    return document


def test_as_of_dates_head_the_table():
    assert _dated_header_row(["(In millions)", "As of May 31, 2026"])
    assert _dated_header_row(["(In millions)", "At May 31, 2026", "At May 31, 2025"])
    assert not _dated_header_row(["(In millions)", "As reported 2,484.3"])


def test_the_balances_are_read_from_their_dated_column():
    document, end = _doc(), date(2026, 5, 31)
    asv = resolve_table(document, TableSource(anchor=ANCHOR, row="As reported ASV", scale=1e6, instant=True), end, "quarter")
    organic = resolve_table(document, TableSource(anchor=ANCHOR, row="Organic ASV", scale=1e6, instant=True), end, "quarter")
    growth = resolve_table(document, TableSource(anchor=ANCHOR, row=r"Organic ASV annual growth rate(?:\([a-z]\))?",
                                                 unit="percent", instant=True), end, "quarter")
    assert (asv.status, asv.value) == (ONE, 2484.3e6)
    assert (organic.status, organic.value) == (ONE, 2485.6e6)
    assert (growth.status, growth.value) == (ONE, 7.1)


def test_another_date_finds_no_column():
    found = resolve_table(_doc(), TableSource(anchor=ANCHOR, row="As reported ASV", scale=1e6, instant=True),
                          date(2026, 8, 31), "quarter")
    assert found.status == NONE
