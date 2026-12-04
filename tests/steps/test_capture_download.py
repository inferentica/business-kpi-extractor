"""Capture falls back to the fetched bytes (contract v2 section 8.4, capture `download`) when the archive lacks the raw
submission: only the exact bytes the source fetched, only when they decode to exactly the text the reader parsed, and
never with an archive key (steps/owner_inputs.py `_capture`)."""
from datetime import date

from kpi_extractor.sources.base import FilingRef
from kpi_extractor.steps.owner_inputs import OwnerInputs

URL = "https://www.sec.gov/Archives/edgar/data/1/000000000126000001/ex99.htm"
REF = FilingRef("0000000001-26-000001", "8-K", date(2026, 10, 30), "earnings_release", URL, period_end=date(2026, 9, 30))
RAW = "<html><body><p>Revenue was $1,234 million.</p></body></html>".encode("utf-8")


class Run(OwnerInputs):
    def __init__(self, fetched):
        self._l5_company = ("co_synthetic", "1")
        self.source = type("Source", (), {"document_bytes": staticmethod(lambda url: fetched.get(url))})()

    def _archive_of(self, ref):
        return None                     # the archive has no raw submission of this filing


def test_the_fetched_bytes_are_registered_as_a_download_when_the_archive_lacks_them():
    run = Run({URL: RAW})
    run._capture(REF, RAW.decode(), "A_", "ex99.htm", "EX-99.1", URL)
    part = run._owner_captured(REF).parts["A_"]
    registration = part.source.payload()
    assert part.raw == RAW and registration["capture"] == "download" and "archive_key" not in registration
    assert registration["document"] == "ex99.htm" and registration["accession"] == REF.accession


def test_bytes_that_are_not_the_text_read_or_a_source_that_keeps_none_register_nothing():
    other = Run({URL: RAW.replace(b"1,234", b"1,235")})
    other._capture(REF, RAW.decode(), "A_", "ex99.htm", "EX-99.1", URL)
    assert other._owner_captured(REF).parts == {}
    keeps_none = Run({})
    keeps_none._capture(REF, RAW.decode(), "A_", "ex99.htm", "EX-99.1", URL)
    assert keeps_none._owner_captured(REF).parts == {}
