"""Sentences a Q4 release words alike for the quarter and the year, told apart by the heading over them, and a line's year
read from its own sentence (owner/text_headings.py, owner/year_rows.py). Words from Builders FirstSource's Q4 2025 release."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, TextBlock
from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.owner.sources import TextReplay, TextSource, text_rule_hash
from kpi_extractor.owner.text_headings import _named, period_over
from kpi_extractor.owner.text_source import enable_text_source, read_text
from kpi_extractor.sources.base import FilingRef

BLOCKS = [
    "Builders FirstSource Reports Fourth Quarter and Full-Year 2025 Results; Provides 2026 Financial Outlook",
    "“Our fourth quarter and full-year performance reflects disciplined execution.” Fourth Quarter 2025 Financial Performance Highlights",
    "•Core organic net sales declined 14.0%. Multi-Family declined 20.4%, Single Family declined 15.4%.",
    "Lower margins and reduced operating leverage. Full-Year 2025 Financial Performance Highlights",
    "•Core organic net sales declined 10.3%. Multi-Family declined 23.5%, Single Family declined 9.0%.",
    "•In 2025, the Company delivered approximately $48 million in productivity savings. 2026 Full Year Total Company Outlook",
    "•Single Family declined 1.0% in our plan.",
]
RULE = dict(document="release", phrase=["single", "family"], unit_words=["%"], unit="percent", direction_words=True,
            provenance={"by": "test", "at": "2026-12-26", "quote": "Single Family declined 15.4%"})


def document(blocks=BLOCKS):
    return Document("https://www.sec.gov/r.htm", blocks={f"P{i}": TextBlock(f"P{i}", text) for i, text in enumerate(blocks)})


def test_the_heading_tells_the_quarter_from_the_year():
    rule = TextSource(**RULE, period_heading=True)
    assert read_text(document(), rule, ("2025", "Q4")).found.value == -15.4
    assert read_text(document(), rule, ("2025", "FY")).found.value == -9.0
    assert read_text(document(), rule, ("2025", "Q3")).found.value is None
    assert read_text(document(), rule).found.value is None
    assert read_text(document(), TextSource(**RULE), ("2025", "Q4")).found.value is None     # two sentences, no heading asked


@pytest.mark.parametrize("heading, period", [
    ("Fourth Quarter 2025", ("2025", "Q4")), ("Full-Year 2025", ("2025", "FY")), ("2026 Full Year", ("2026", "FY")),
    ("Full Year 2022 Compared to Full Year 2021", ("2022", "FY")), ("Fourth Quarter and Full-Year 2025", None),
    ("Fourth Quarter", None)])
def test_a_heading_names_one_period_or_none(heading, period):
    assert _named(heading) == period
    text = document([f"Text above. {heading} Highlights", "Single Family declined 9.0%."])
    assert period_over(text, "P1", 0) == period


def test_no_heading_or_a_title_of_two_periods_reads_nothing():
    rule = TextSource(**RULE, period_heading=True)
    for first in (BLOCKS[0], "our fourth quarter 2025 results", "Fourth Quarter Highlights"):
        assert read_text(document([first, BLOCKS[2]]), rule, ("2025", "Q4")).found.value is None


def test_the_heading_is_part_of_the_rule_only_when_set():
    assert text_rule_hash(TextSource(**RULE)) == text_rule_hash(TextSource(**RULE, period_heading=False))
    assert text_rule_hash(TextSource(**RULE)) != text_rule_hash(TextSource(**RULE, period_heading=True))


RELEASE = FilingRef("acc-rel", "8-K", date(2026, 2, 17), "earnings_release", "https://www.sec.gov/r.htm", period_end=date(2025, 12, 31))
TENK = FilingRef("acc-10k", "10-K", date(2026, 2, 18), "periodic_report", "https://www.sec.gov/k.htm", period_end=date(2025, 12, 31))


def enabled(**rule):
    source = TextSource(**{**RULE, **rule})
    return enable_text_source(source, TextReplay(at="2026-12-26", code_version="t", rule=text_rule_hash(source), quarters=2, matched=2)
                              ).model_dump(mode="json")


def yearly(mapping, kept=("2024",), filings=None):
    def row(year, period, end):
        return {"symbol": "BLDR", "group_key": "kpi_operating", "kpi_key": "single", "fiscal_year": year, "fiscal_period": period,
                "period_end": end, "group_label": "Operating Metrics", "group_kind": "metric", "group_order": 0, "kpi_order": 0,
                "kpi_label": "Core Organic Growth, Single-Family", "unit": "percent", "currency": "USD", "value": -2.0, "method": "ai",
                "validation_status": "verified", "owner_decision": "confirmed", "source_accession": "old", "source_url": "", "locator": {}}
    rows = [row("2025", "Q3", "2025-09-30"), *(row(year, "FY", f"{year}-12-31") for year in kept)]
    plan = OwnerRefresh("BLDR", {"model": "owner", "version": 1, "sources": {"lines": {"kpi_operating.single": mapping}}}, rows, filings or {},
                        facts=lambda ref: None, document=lambda ref: document() if ref.form == "8-K" else None).plan([TENK], [RELEASE])
    return {r["fiscal_period"]: r["value"] for r in plan.rows}, [(h.fiscal_period, h.kind) for h in plan.hand]


def test_the_year_is_read_from_its_own_sentence():
    rule = enabled(period_heading=True)
    assert yearly({"text": rule, "text_year": rule}) == ({"Q4": -15.4, "FY": -9.0}, [])


def test_the_year_is_read_with_the_10k_after_the_release():
    rule = enabled(period_heading=True)
    read, hand = yearly({"text": rule, "text_year": rule}, filings={"acc-rel": {"accession": "acc-rel", "status": "processed"}})
    assert read["FY"] == -9.0


def test_a_kept_year_without_a_sentence_is_asked_for():
    rule = enabled(period_heading=True)
    assert yearly({"text": rule}) == ({"Q4": -15.4}, [("FY", "missing")])
    assert yearly({"text": rule}, kept=("2020",)) == ({"Q4": -15.4}, [])      # the owner's years stopped long ago


def test_a_line_read_by_hand_is_asked_for_its_year_too():
    assert yearly({"hand": "no fixed wording"}) == ({}, [("Q4", "hand"), ("FY", "hand")])
    assert yearly({"hand": "no fixed wording"}, kept=()) == ({}, [("Q4", "hand")])            # no year is kept
