"""Anchors matched without the characters that print nothing, and owner figures compared at their printed rounding
(owner/resolve.py, owner/periods.py). Rows and captions are copied from the real filings: Kroger's Q2 and Q3 fiscal 2026
10-Qs (sales table) and Ciena's Q4 fiscal 2026 release and 10-K (2026-12-10/11)."""
from datetime import date

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.periods import differs_from_printed, printed_step
from kpi_extractor.owner.resolve import ONE, anchor_pattern, resolve_table
from kpi_extractor.owner.sources import TableSource

ZW = "​"
# The anchor the Q2 10-Q gave: zero-width spaces kept between its headings.
STORED_ANCHOR = f"{ZW}\\ {ZW}\\ RESULTS\\ OF\\ OPERATIONS\\ {ZW}\\ Sales\\ Total\\ Sales"
ROWS = [
    ["($ in millions)", "Third Quarter Ended", "", "", ""],
    ["", "November 7,", "Percentage", "November 8,", "Percentage"],
    ["", "2026", "Change (1)", "2025", "Change (2)"],
    ["Total sales to retail customers without fuel (5)", "$ 30,319", "(0.1) %", "$ 30,362", "1.1 %"],
    ["Supermarket fuel sales", "4,222", "33.2 %", "3,170", "(4.9) %"],
    ["Other sales (6)", "333", "1.8 %", "327", "18.5 %"],
    ["Total sales", "$ 34,874", "3.0 %", "$ 33,859", "0.7 %"],
]


def _document(context: str) -> Document:
    return Document(source_url="x", tables={"T81": Table("T81", context, ROWS)})


def _read(document: Document, row: str) -> float | None:
    source = TableSource(anchor=STORED_ANCHOR, row=row, scale=1_000_000)
    found = resolve_table(document, source, date(2026, 11, 7), "quarter")
    return found.value if found.status == ONE else None


def test_a_page_number_between_invisible_heading_gaps_still_finds_the_table():
    # Q3's 10-Q printed its page number (26) where Q2's had only zero-width spaces.
    q3 = _document(f"(continued) ($ in millions, except per share amounts) {ZW} {ZW} 26 {ZW} RESULTS OF OPERATIONS {ZW} "
                   f"Sales Total Sales ($ in millions) {ZW}")
    assert _read(q3, r"Supermarket\ fuel\ sales") == 4_222_000_000
    assert _read(q3, r"Other\ sales") == 333_000_000


def test_the_anchor_still_finds_the_layout_it_was_taken_from():
    q2 = _document(f"(continued) {ZW} {ZW} RESULTS OF OPERATIONS {ZW} Sales Total Sales ($ in millions) {ZW}")
    assert _read(q2, r"Supermarket\ fuel\ sales") == 4_222_000_000


def test_an_anchor_without_invisibles_is_unchanged_and_other_words_never_match():
    assert anchor_pattern(r"Financial\ Performance\ by\ Segment").pattern == r"Financial\ Performance\ by\ Segment"
    assert anchor_pattern(STORED_ANCHOR).pattern == r"RESULTS\ OF\ OPERATIONS\ Sales\ Total\ Sales"
    assert _read(_document("RESULTS OF OPERATIONS Net Sales by Segment"), r"Supermarket\ fuel\ sales") is None


def _stored(value: float, **locator) -> dict:
    return {"value": value, "locator": locator}


def test_a_printed_figure_is_rounded_to_its_last_printed_digit():
    assert printed_step(_stored(92_400_000, quote="Maintenance, Support, and Learning 92.4 5.2 82.5 6.1")) == 100_000
    assert printed_step(_stored(48_900_000, value_text="48.9")) == 100_000
    assert printed_step(_stored(1_806_000, value_text="$1,806")) == 1_000
    assert printed_step(_stored(5.0)) == 1.0 and printed_step({"value": 5.0, "locator": None}) == 1.0


def test_an_exact_10k_figure_within_the_printed_rounding_is_no_other_figure():
    # Ciena's 10-K XBRL against the release's printed $ millions: the year as tagged, and the fourth quarter as the year
    # less nine months.
    assert not differs_from_printed(48_867_000, _stored(48_900_000, value_text="48.9"))
    assert not differs_from_printed(92_452_000, _stored(92_400_000, quote="Maintenance, Support, and Learning 92.4 5.2"))
    # One printed digit off is another figure; so is any gap where the printed rounding is not known.
    assert differs_from_printed(92_560_000, _stored(92_400_000, value_text="92.4"))
    assert differs_from_printed(48_867_000, _stored(48_900_000))
