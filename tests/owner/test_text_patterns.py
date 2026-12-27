"""Sentences read by their whole wording (owner/text_patterns.py). The words are Packaging Corp's (10-K 2025, 10-Qs and
releases of 2025 and 2026) and Masco's (releases of 2025 and 2026)."""
import pytest

from kpi_extractor.documents.document import Document, TextBlock
from kpi_extractor.mappings.record import MappingError, locator_of
from kpi_extractor.owner.periods import Reading
from kpi_extractor.owner.read_evidence import reading_evidence
from kpi_extractor.owner.sources import TextSource, text_rule_hash
from kpi_extractor.owner.text_source import read_text, text_problems

PROVENANCE = {"by": "owner", "at": "2026-12-26", "quote": "export prices were flat"}
PERCENT = dict(unit="percent", unit_words=["%"], direction_words=True)
EXPORT = [r"^\W*In the {quarter} quarter of {fy}, .*? export prices were (?P<figure>\d[\d.]*%) (?P<direction>higher|lower)",
          r"^\W*In the {quarter} quarter of {fy}, .*? export prices were (?P<figure>flat)"]
TONS = r"inventory was .*?(?:(?P<direction>up|down) )(?P<figure>\d[\d,]*) tons (?:from|compared to) the "


def rule(patterns, **change) -> TextSource:
    return TextSource(**{"document": "report", "patterns": patterns, "provenance": PROVENANCE, **change})


def document(*blocks: str) -> Document:
    return Document("https://www.sec.gov/x.htm", blocks={f"P{i}": TextBlock(f"P{i}", text) for i, text in enumerate(blocks)})


def value(doc, source, period=("2026", "Q3")):
    return read_text(doc, source, period).found.value


@pytest.mark.parametrize("words, expected", [("12.2% higher", 12.2), ("4.1% lower", -4.1), ("flat", 0), ("flat (0.2%)", None),
                                             ("strong", None)])
def test_a_word_after_the_figure_or_flat_gives_the_growth(words, expected):
    doc = document(f"Prices rose. In the third quarter of 2026, our domestic containerboard prices were 11.5% higher, while "
                   f"export prices were {words} compared to the same period in 2025. In the first nine months of 2026, our "
                   "domestic containerboard prices were 6.1% higher, while export prices were 4.1% higher.")
    assert value(doc, rule(EXPORT, **PERCENT)) == expected
    assert value(doc, rule(EXPORT, **PERCENT), ("2026", "Q2")) is None       # another quarter's sentence
    assert value(doc, rule(EXPORT, **PERCENT), ("2026", "FY")) is None       # the pattern names a quarter, a year has none


@pytest.mark.parametrize("sentence", [
    "Containerboard inventory was up 34,000 tons compared to the second quarter of 2026 and down 29,000 tons compared to the third quarter of 2025.",
    "Containerboard inventory was down 29,000 tons from the third quarter of 2025 and up 34,000 tons compared to the second quarter of 2026."])
def test_the_comparison_named_after_the_figure_picks_it(sentence):
    year = rule([TONS + "{quarter} quarter of {last_fy}"], unit="count", direction_words=True)
    quarter = rule([TONS + "{prior_quarter} quarter of {prior_fy}"], unit="count", direction_words=True)
    assert (value(document(sentence), year), value(document(sentence), quarter)) == (-29000, 34000)


def test_the_quarter_before_a_first_quarter_is_last_years_fourth():
    doc = document("Containerboard inventory was down 39,000 tons compared to the fourth quarter of 2025 and up 48,000 tons "
                   "compared to the first quarter of 2025.")
    assert value(doc, rule([TONS + "{prior_quarter} quarter of {prior_fy}"], unit="count", direction_words=True), ("2026", "Q1")) == -39000


def test_a_count_written_as_a_word():
    mills = rule([r"\bWe operate (?P<figure>\w+) mills and"], unit="count")
    assert value(document("We operate ten mills and 91 corrugated products plants."), mills) == 10
    assert value(document("We operate several mills and 91 corrugated products plants."), mills) is None


def test_every_wording_of_a_line_and_only_one_figure():
    local = rule([r"^\W*Plumbing Products’ net sales .*?; in local currency,? net sales (?P<direction>increased|decreased) (?P<figure>\d+ percent)",
                  r"^\W*Plumbing Products’ net sales (?!.*currency)(?P<direction>increased|decreased) (?P<figure>\d+ percent)"], **PERCENT)
    assert value(document("◦Plumbing Products’ net sales increased 9 percent; in local currency net sales increased 7 percent "
                          "◦Decorative Architectural Products’ net sales were in line with prior year"), local) == 7
    # Bullets run on in one block: the next bullet's currency clause is not this bullet's.
    assert value(document("◦Plumbing Products’ net sales decreased 3 percent ◦In local currency, North American sales "
                          "decreased 5 percent"), local) == -3
    assert value(document("•Plumbing Products’ net sales decreased 3 percent", "•Plumbing Products’ net sales increased 4 percent"), local) is None


def test_flat_is_a_printed_zero_and_claims_no_evidence_record():
    doc = document("In the third quarter of 2026, export prices were flat.")
    source = rule([r"In the {quarter} quarter of {fy}, export prices were (?P<figure>flat)"], **PERCENT)
    got = read_text(doc, source, ("2026", "Q3"))
    assert got.found.value == 0 and got.found.locator["value_text"] == "flat"
    assert not text_problems({"value": 12.2, "unit": "percent"}, source, got.found)
    assert reading_evidence(Reading(got.found, "report", None, "", 1.0, source), doc, None, None) is None


@pytest.mark.parametrize("change", [
    {"patterns": [r"prices were \d+%"]}, {"patterns": [r"(?P<figure>\d+"]}, {"patterns": [r"(?P<figure>\d+)(?P<other>x)"]},
    {"patterns": [r"(?P<figure>\d+)"], "phrase": ["export", "prices"]}, {"patterns": [r"(?P<figure>\d+)"], "number": 1},
    {"patterns": []}])
def test_a_pattern_names_its_figure_and_stands_alone(change):
    with pytest.raises(ValueError):
        TextSource(**{"document": "report", "provenance": PROVENANCE, **change})


def test_a_phrase_rule_is_as_it_was():
    plain = TextSource(phrase=["export", "prices"], provenance=PROVENANCE)
    assert "patterns" not in plain.model_dump(mode="json")
    assert text_rule_hash(plain) != text_rule_hash(rule([r"(?P<figure>\d+)"]))
    with pytest.raises(MappingError):
        locator_of(rule([r"(?P<figure>\d+)"]), "report")


def test_one_rule_reads_the_quarter_and_the_year_by_their_titles():
    table = "As Reported Organic % Change Volume/ Mix Price % Change Total Consumer"
    doc = document(f"Fourth Quarter 2025 {table} 3.9 % 1.0 % 2.1 % 3.1 % Fiscal Year 2025 {table} 2.6 % 2.1 % — % 2.4 %")
    price = rule([r"{period}\s+As Reported(?:(?!Fiscal\s+Year).)*?Total Consumer (?:\S+ % ){2}(?P<figure>[\d.]+ %|— %)"],
                 unit="percent", unit_words=["%"])
    assert value(doc, price, ("2025", "Q4")) == 2.1
    got = read_text(doc, price, ("2025", "FY"))
    assert (got.found.status, got.found.value) == ("one", 0)                       # "— %" is a printed zero
    assert not text_problems({"value": 0.3, "unit": "percent"}, price, got.found)
    assert value(doc, price, ("2024", "FY")) is None
    assert value(doc, price, ("2025", "H1")) is None


def test_a_printed_zero_percent_is_a_figure_and_a_zero_amount_is_not():
    growth = rule([r"volume was (?P<figure>[\d.]+%)"], unit="percent", unit_words=["%"])
    assert not text_problems({"value": 4, "unit": "percent"}, growth, read_text(document("Our volume was 0.0% in the quarter."), growth).found)
    count = rule([r"We operate (?P<figure>\d+) mills"], unit="count")
    assert text_problems({"value": 4, "unit": "count"}, count, read_text(document("We operate 0 mills."), count).found)
