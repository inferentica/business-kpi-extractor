"""Native PDF values as `page` evidence: where they stand, that they reopen, and when they are only partial."""
import pytest

pytest.importorskip("pdfplumber")  # optional: the `pdf` extra

from kpi_extractor.documents.page_records import reopen_page
from kpi_extractor.documents.pdf_pages import read_pdf_page
from kpi_extractor.evidence import evidence_problem
from kpi_extractor.readers.page_evidence import pdf_value_evidence
from tests.pages.pdf_builder import make_pdf, shown_texts
from tests.pages.sources import source_of

# A small statement: a heading row of years over December 31, then rows. (x, y) are as the page is shown.
TABLE = [(50, 520, 12, "Cash and cash equivalents"), (380, 560, 12, "2001"), (380, 544, 12, "December"), (460, 544, 12, "31"),
         (380, 520, 12, "37,556.3"), (460, 520, 12, "(1,073.0)"), (50, 496, 12, "Total assets"), (380, 496, 12, "37,556.3"),
         (460, 496, 12, "9,999.0")]


NEAR_CASH, NEAR_TOTAL = (400, 523), (400, 499)   # stored page space of the unrotated page (rotation 0 in these tests)


def _pdf(rotate=0, texts=TABLE):
    return make_pdf([{"mediabox": [0, 0, 612, 792], "rotate": rotate, "texts": shown_texts(rotate, texts)}])


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_a_text_layer_value_is_evidence_that_reopens_whatever_the_pages_rotation(rotate):
    raw = _pdf(rotate)
    page = read_pdf_page(raw, 1)
    evidence = pdf_value_evidence(source_of("report.pdf", raw), page, "(1,073.0)", reader_version="test-1",
                                  series="Cash and cash equivalents", category="December 31, 2001",
                                  header=("2001", "December 31"), unit_text="NT$", scale_text="in millions")
    payload = evidence.payload()
    assert evidence_problem(payload) is None and evidence.completeness == "reproducible"
    locator = payload["locator"]
    assert (locator["page"], locator["space"], locator["origin"], locator["rotation"], locator["crop"]) == (1, "pdf_points", "bottom_left", rotate, None)
    assert locator["page_size"] == {"width": 612, "height": 792} and locator["value_source"] == "text_layer"
    assert locator["readers"] == [{"reader": "pdf-layout", "version": "test-1", "family": "pdfplumber"}]
    assert payload["printed_text"] == "(1,073.0)" and payload["verification"]["reopened_text"] == "(1,073.0)"
    assert payload["reader"] == "pdf-layout" and payload["document_sha256"] == source_of("report.pdf", raw).sha256
    # The box reopens to exactly the printed text in the original bytes.
    assert reopen_page(evidence.locator, raw) == "(1,073.0)"


def test_the_row_and_the_columns_headers_are_found_from_the_words_around_the_value():
    raw = _pdf()
    page = read_pdf_page(raw, 1)
    evidence = pdf_value_evidence(source_of("report.pdf", raw), page, "37,556.3", reader_version="test-1",
                                  near=NEAR_CASH, unit_text="NT$")
    locator = evidence.payload()["locator"]
    assert locator["label"] == {"series": "Cash and cash equivalents", "category": "2001 December"}
    assert locator["column_header"] == ["2001", "December"]
    # The same figure on another row is another place: `near` chooses, and no choice with two places gives nothing.
    second = pdf_value_evidence(source_of("report.pdf", raw), page, "37,556.3", reader_version="test-1", near=NEAR_TOTAL)
    assert second.payload()["locator"]["label"]["series"] == "Total assets"
    assert pdf_value_evidence(source_of("report.pdf", raw), page, "37,556.3", reader_version="test-1") is None
    assert pdf_value_evidence(source_of("report.pdf", raw), page, "12,345", reader_version="test-1") is None


def test_a_locator_that_does_not_reopen_in_the_registered_bytes_is_partial():
    raw = _pdf()
    page = read_pdf_page(raw, 1)
    other = _pdf(texts=[(380, 520, 12, "38,840.2")])   # the same place, another printed value
    evidence = pdf_value_evidence(source_of("report.pdf", other), page, "37,556.3", reader_version="test-1", near=NEAR_CASH,
                                  series="Cash", category="2001", header=("2001",))
    assert evidence.completeness == "partial" and evidence.verification is None and evidence_problem(evidence.payload()) is None


def test_missing_registration_or_label_context_keeps_the_reading_partial():
    raw = _pdf()
    page = read_pdf_page(raw, 1)
    unregistered = pdf_value_evidence(source_of("report.pdf", raw, document_ref=None), page, "37,556.3", reader_version="test-1",
                                      near=NEAR_CASH, series="Cash", category="2001")
    assert unregistered.completeness == "partial"
    no_category = pdf_value_evidence(source_of("report.pdf", raw), page, "(1,073.0)", reader_version="test-1", series="Cash",
                                     header=())
    assert no_category.completeness == "partial"


def test_the_reader_configuration_names_the_library_so_it_changes_the_fingerprint():
    raw = _pdf()
    page = read_pdf_page(raw, 1)
    evidence = pdf_value_evidence(source_of("report.pdf", raw), page, "(1,073.0)", reader_version="test-1", series="Cash",
                                  category="2001", header=("2001",))
    assert evidence.reader_config.startswith("sha256:") and len(evidence.reader_config) == 71
