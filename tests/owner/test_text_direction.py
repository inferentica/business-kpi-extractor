"""Growth sentences whose sign is a word (owner/text_direction.py), and a sentence a filing prints twice. The PTC sentences
are from its 10-Qs and 10-K of fiscal 2026 (0001193125-26-470217 and the three before it), CDW's from its 2025 10-K."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table, TextBlock
from kpi_extractor.mappings.record import _TEXT_RULE
from kpi_extractor.owner.periods import Reading
from kpi_extractor.owner.read_evidence import reading_evidence
from kpi_extractor.owner.resolve import NONE, ONE, _columns, _first_data_row, resolve_table
from kpi_extractor.owner.sources import TableSource, TextSource, text_rule_hash
from kpi_extractor.owner.text_source import read_text

PROVENANCE = {"by": "owner", "at": "2026-12-25", "quote": "PLM ARR grew 13% (9% constant currency) from Q1'25 to Q1'26"}


def growth(number=0, **change) -> TextSource:
    return TextSource(**{"phrase": ["plm", "arr"], "unit_words": ["%"], "unit": "percent", "document": "report",
                         "sentence": r"PLM ARR (?:grew|decreased) \d+% \([^)]*constant currency\) from", "number": number,
                         "direction_words": True, "provenance": PROVENANCE, **change})


def document(*sentences: str) -> Document:
    return Document("https://www.sec.gov/x.htm", blocks={f"P{i}": TextBlock(f"P{i}", text) for i, text in enumerate(sentences)})


@pytest.mark.parametrize("text, reported, constant", [
    ("PLM ARR grew 13% (9% constant currency) from Q1'25 to Q1'26, primarily driven by Windchill and Codebeamer.", 13, 9),
    ("PLM ARR decreased 1% (3% constant currency) from Q2’25 to Q2'26, reflecting the impact of the divestiture.", -1, -3),
    ("PLM ARR decreased 2% (1% constant currency) from September 30, 2025 to September 30, 2026.", -2, -1),
    # A noun beside the figure is that figure's own direction (PTC prints this form in its sentences by region).
    ("PLM ARR grew 4% (1% decrease in constant currency) from Q2'25 to Q2'26.", 4, -1),
    ("PLM ARR decreased 2% (5% increase in constant currency) from Q3'25 to Q3'26.", -2, 5),
])
def test_the_sign_is_the_sentences_word(text, reported, constant):
    regions = "PLM ARR decreased 5% (5% constant currency) in the Americas and grew 4% (1% decrease in constant currency) in Europe."
    doc = document(text, regions)
    first, second = read_text(doc, growth()), read_text(doc, growth(1))
    assert (first.found.status, first.exact, second.found.status, second.exact) == (ONE, reported, ONE, constant)
    assert first.found.locator["direction"] in ("grew", "decreased")


@pytest.mark.parametrize("text", [
    "PLM ARR was 4% (2% constant currency) from Q1'25 to Q1'26.",                            # no direction
    "PLM ARR decreased, after it grew last year, 4% (2% constant currency) from Q1'25.",     # two that disagree
])
def test_no_single_direction_reads_nothing(text):
    got = read_text(document(text), growth(sentence=None))
    assert got.found.status == NONE and "a rise or a fall" in got.found.reason


def test_the_direction_is_part_of_the_rule_only_when_set():
    plain = growth(direction_words=False)
    assert text_rule_hash(plain) != text_rule_hash(growth()) and "direction_words" in _TEXT_RULE
    data = plain.model_dump(mode="json")
    data.pop("direction_words")
    assert text_rule_hash(TextSource.model_validate(data)) == text_rule_hash(plain)
    assert read_text(document("PLM ARR decreased 2% (1% constant currency) from Q1'25."), plain).exact == 2    # as before


def test_a_fall_claims_no_typed_evidence_and_a_rise_does():
    for text, claimed in (("PLM ARR grew 13% (9% constant currency) from Q1'25.", True),
                          ("PLM ARR decreased 2% (1% constant currency) from Q1'25.", False)):
        doc = document(text)
        reading = Reading(read_text(doc, growth()).found, "report", None, "10-K x", 1.0, growth())
        assert (reading_evidence(reading, doc, None, None) is not None) is claimed


COWORKERS = "Our solutions are delivered through approximately {} customer-facing coworkers, including sellers."


def coworkers() -> TextSource:
    return TextSource(phrase=["delivered", "through", "approximately"], unit="count", document="report", provenance=PROVENANCE)


def test_a_sentence_repeated_with_the_same_figure_is_read_once():
    got = read_text(document(COWORKERS.format("10,500"), "Other words.", COWORKERS.format("10,500")), coworkers())
    assert (got.found.status, got.exact, got.found.locator["block"]) == (ONE, 10500, "P0")


@pytest.mark.parametrize("second", [COWORKERS.format("10,600"), "Services delivered through approximately several partners.",
                                    COWORKERS.format("10,500%")])
def test_repeated_words_with_another_figure_or_none_stay_ambiguous(second):
    got = read_text(document(COWORKERS.format("10,500"), second), coworkers())
    assert got.found.status == NONE and "2 sentences" in got.found.reason


def test_a_day_caption_over_a_row_of_years_is_a_header():
    # PTC's 10-K: "30" of "Year ended September 30," was taken for the table's first figure, so no column had a date.
    table = Table("T", "Software Revenue by Product Group", [
        ["(Dollar amounts in millions)", "Year ended September 30,", "", "Percent Change", ""],
        ["", "2026", "2025", "Actual", "Constant Currency"],
        ["PLM", "$1,603.6", "$1,639.0", "(2)%", "(4)%"],
        ["CAD", "1,035.5", "992.9", "4%", "2%"]])
    assert _first_data_row(table) == 2 and [_columns(table)[col][0] for col in (3, 4)] == [[], []]
    doc = Document("https://www.sec.gov/x.htm", tables={"T": table})
    source = TableSource(anchor="Software Revenue by Product Group", row="PLM", scale=1e6)
    assert resolve_table(doc, source, date(2026, 9, 30), "fy").value == 1_603_600_000
    assert resolve_table(doc, source, date(2025, 9, 30), "fy").value == 1_639_000_000
    assert resolve_table(doc, source, date(2026, 9, 30), "quarter").status == NONE
