"""Text evidence: a figure in a quoted sentence, located by its block and reopened in the document's bytes."""
import json
from dataclasses import replace
from pathlib import Path

import pytest

from kpi_extractor.documents.document import parse_document
from kpi_extractor.evidence import evidence_problem
from kpi_extractor.readers.text_evidence import (block_sha256, block_text, printed_figures, reopen_text, text_evidence,
                                                 unit_words_of)
from kpi_extractor.sources.documents import SourceDocument

URL = "https://example.test/ex99.htm"
SENTENCE = "Total allowance for credit losses to total loans was 1.65% at June 30, 2022."
PAGE = f"""<html><body><h1>Highlights</h1>
<p>Net revenue was $32.5 billion, up 4% from the prior year.</p>
<p>{SENTENCE}</p>
<p>Deposits of (1,234) million were offset by 5% growth and 5% in fees.</p>
</body></html>"""


def register(raw: bytes) -> SourceDocument:
    return SourceDocument.from_bytes(raw, company_id="co_test", cik="1", accession="0000000001-26-000001", document="ex99.htm",
                                     document_type="EX-99.1", form="8-K", url=URL, capture="fixture",
                                     disclosed_at="2026-07-30T21:05:00Z", disclosed_precision="second", disclosed_basis="edgar_acceptance")


def build(page: str = PAGE, quote: str = SENTENCE, value: str = "1.65%", **kw):
    raw = page.encode()
    document = parse_document(raw, URL)
    block = next(key for key, b in document.blocks.items() if quote in b.text)
    return text_evidence(document, block, quote, value, register(raw), raw, **kw), raw, document


def test_the_shared_fixtures_sentence_gives_the_fixtures_offset_and_unit_words():
    evidence, _, _ = build()
    loc = evidence.locator
    assert loc.quote == SENTENCE and loc.value_text == "1.65%" and loc.value_offset == 53 and loc.unit_words == ("%",)
    fixture = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "evidence_v2" / "valid_text.json").read_text())
    assert fixture["evidence"]["locator"]["value_offset"] == loc.value_offset and fixture["evidence"]["locator"]["unit_words"] == ["%"]


def test_a_quoted_sentence_reopens_and_the_record_is_reproducible_and_valid():
    evidence, raw, _ = build()
    assert evidence.completeness == "reproducible" and evidence.verification.reopened_text == "1.65%"
    assert evidence_problem(evidence.payload()) is None
    assert reopen_text(evidence.locator, raw, URL) == "1.65%"
    assert evidence.payload()["source_published_at"] == "2026-07-30T21:05:00Z"


def test_figures_are_read_by_code_with_their_offsets_as_printed():
    text = "Net revenue was $32.5 billion, up 4% from (1,234) and 12 percent."
    assert [t for t, _ in printed_figures(text)] == ["$32.5 billion", "4%", "(1,234)", "12 percent"]
    assert all(text[o:o + len(t)] == t for t, o in printed_figures(text))
    assert unit_words_of(text) == ("$", "billion", "%", "percent")


def test_scale_and_currency_words_reach_the_envelope():
    evidence, _, _ = build(quote="Net revenue was $32.5 billion, up 4% from the prior year.", value="$32.5 billion")
    assert (evidence.unit_text, evidence.scale_text) == ("$", "billion") and evidence.completeness == "reproducible"
    assert evidence.locator.unit_words == ("$", "billion", "%")


def test_a_value_the_quote_does_not_print_is_refused_not_stored():
    raw = PAGE.encode()
    document = parse_document(raw, URL)
    block = next(key for key, b in document.blocks.items() if SENTENCE in b.text)
    for value in ("1.66%", "1.65", "165%"):
        with pytest.raises(ValueError):
            text_evidence(document, block, SENTENCE, value, register(raw), raw)
    with pytest.raises(ValueError):
        text_evidence(document, block, "Total allowance is up.", "1.65%", register(raw), raw)


def test_a_figure_printed_twice_in_a_quote_needs_its_offset():
    quote = "Deposits of (1,234) million were offset by 5% growth and 5% in fees."
    raw = PAGE.encode()
    document = parse_document(raw, URL)
    block = next(key for key, b in document.blocks.items() if quote in b.text)
    with pytest.raises(ValueError):
        text_evidence(document, block, quote, "5%", register(raw), raw)
    second = text_evidence(document, block, quote, "5%", register(raw), raw, value_offset=quote.rindex("5%"))
    assert second.locator.value_offset == quote.rindex("5%") and second.completeness == "reproducible"
    assert reopen_text(replace(second.locator, value_offset=quote.index("5%")), raw, URL) == "5%"  # the first 5% is a 5% too
    assert reopen_text(replace(second.locator, value_offset=quote.index("5%") + 1), raw, URL) is None


def test_changed_wording_or_a_changed_figure_in_the_block_finds_nothing():
    evidence, raw, _ = build()
    loc = evidence.locator
    assert reopen_text(loc, raw.replace(b"was 1.65%", b"stood at 1.65%"), URL) is None
    assert reopen_text(loc, raw.replace(b"1.65%", b"1.56%"), URL) is None
    assert reopen_text(loc, raw.replace(b"Net revenue", b"Revenue"), URL) is None   # another sentence in the block changed: its hash did
    assert reopen_text(loc, raw.replace(b"<p>Total", b"<p>  Total   "), URL) == "1.65%"  # spacing alone is not wording


def test_a_repeated_sentence_in_one_block_is_ambiguous():
    twice = PAGE.replace(f"<p>{SENTENCE}</p>", f"<p>{SENTENCE}</p><p>{SENTENCE}</p>")
    raw = twice.encode()
    document = parse_document(raw, URL)
    block = next(key for key, b in document.blocks.items() if SENTENCE in b.text)
    with pytest.raises(ValueError):
        text_evidence(document, block, SENTENCE, "1.65%", register(raw), raw)
    evidence, _, _ = build()
    assert reopen_text(evidence.locator, raw, URL) is None


def test_the_block_is_pinned_by_its_id_position_and_hash():
    evidence, raw, _ = build()
    loc = evidence.locator
    assert reopen_text(replace(loc, block_id="P9"), raw, URL) is None
    assert reopen_text(replace(loc, block_index=loc.block_index + 1), raw, URL) is None
    assert reopen_text(replace(loc, block_sha256="0" * 64), raw, URL) is None
    assert loc.block_sha256 == block_sha256(block_text("Highlights Net revenue was $32.5 billion, up 4% from the prior year. " + SENTENCE
                                                       + " Deposits of (1,234) million were offset by 5% growth and 5% in fees."))


def test_other_bytes_or_none_make_the_record_partial():
    evidence, raw, document = build()
    source, block = register(raw), evidence.locator.block_id
    assert text_evidence(document, block, SENTENCE, "1.65%", source, raw.replace(b"1.65%", b"1.56%")).completeness == "partial"
    assert text_evidence(document, block, SENTENCE, "1.65%", source, None).completeness == "partial"
    assert text_evidence(document, block, SENTENCE, "1.65%", None, raw).completeness == "partial"
