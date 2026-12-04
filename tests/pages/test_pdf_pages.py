"""Native PDF words in the stored page's space: every rotation, an offset MediaBox, and reopening."""
import pytest

pytest.importorskip("pdfplumber")  # optional: the `pdf` extra

from kpi_extractor.documents.pdf_pages import read_pdf_page, reopen_pdf, shown_to_stored, words_in
from tests.pages.pdf_builder import expected_box, make_pdf

TEXT = "1,234.5"


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
@pytest.mark.parametrize("origin", [(0, 0), (10, 20)])
def test_a_words_box_is_in_the_stored_page_whatever_the_rotation_or_offset(rotate, origin):
    ox, oy = origin
    pdf = make_pdf([{"mediabox": [ox, oy, ox + 612, oy + 792], "rotate": rotate, "texts": [(ox + 100, oy + 200, 12, TEXT)]}])
    page = read_pdf_page(pdf, 1)
    # The page is described as stored: unrotated width and height, the rotation recorded apart.
    assert (page.width, page.height, page.rotation) == (612, 792, rotate)
    word = next(w for w in page.words if w.text == TEXT)  # the text layer reads left to right as displayed
    for got, want in zip(word.bbox, expected_box(100, 200, rotate)):
        assert got == pytest.approx(want, abs=0.6)
    assert 0 <= word.bbox[0] < word.bbox[2] <= page.width and 0 <= word.bbox[1] < word.bbox[3] <= page.height


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_reopening_a_box_finds_the_same_printed_text_and_a_box_elsewhere_finds_nothing(rotate):
    pdf = make_pdf([{"mediabox": [0, 0, 612, 792], "rotate": rotate,
                     "texts": [(100, 200, 12, TEXT), (300, 500, 12, "(1,574)"), (100, 400, 12, "other")]}])
    page = read_pdf_page(pdf, 1)
    box = next(w.bbox for w in page.words if w.text == "(1,574)")
    assert reopen_pdf(pdf, 1, box) == "(1,574)"
    assert reopen_pdf(pdf, 1, (500, 600, 540, 620)) is None   # nothing printed there
    assert reopen_pdf(pdf, 2, box) is None                     # the page does not exist
    assert reopen_pdf(b"not a pdf", 1, box) is None


def test_brackets_set_apart_from_their_figure_are_one_printed_value():
    pdf = make_pdf([{"mediabox": [0, 0, 612, 792], "texts": [(100, 200, 12, "("), (106, 200, 12, "44.0"), (130, 200, 12, ")")]}])
    page = read_pdf_page(pdf, 1)
    assert [word.text for word in page.words] == ["(44.0)"]


def test_shown_to_stored_is_the_inverse_of_turning_the_page_clockwise():
    # A box at the shown top-left of a landscape display (rotation 90) is at the stored page's bottom-left.
    assert shown_to_stored((0, 0, 10, 5), 612, 792, 90) == (0, 0, 5, 10)
    assert shown_to_stored((0, 0, 10, 5), 612, 792, 180) == (602, 0, 612, 5)
    assert shown_to_stored((0, 0, 10, 5), 612, 792, 270) == (607, 782, 612, 792)
    assert shown_to_stored((0, 0, 10, 5), 612, 792, 0) == (0, 787, 10, 792)
    with pytest.raises(ValueError):
        shown_to_stored((0, 0, 1, 1), 612, 792, 45)


def test_words_in_a_box_come_in_reading_order():
    pdf = make_pdf([{"mediabox": [0, 0, 612, 792], "texts": [(200, 500, 12, "second"), (100, 500, 12, "first"), (100, 480, 12, "below")]}])
    page = read_pdf_page(pdf, 1)
    assert [w.text for w in words_in(page, (90, 470, 300, 520))] == ["first", "second", "below"]
