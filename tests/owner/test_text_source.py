"""Owner lines read from a sentence: the `text` source mapping (schema version 2, owner/text_source.py; contracts X-3,
acceptance P2-08). A mapping reads by code only after a replay over the line's stored quarters read no wrong figure;
missing, changed or ambiguous wording gives no figure and the line goes to the owner's hand queue. Existing mappings
(no schema version) parse exactly as before."""
import gzip
import json
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from kpi_extractor.documents.document import Document, TextBlock, parse_document
from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.owner.resolve import NONE, ONE
from kpi_extractor.owner.sources import (LineMapping, OwnerSources, TextSource, parse_sources, text_mapping_ref,
                                         text_rule_hash)
from kpi_extractor.owner.text_source import (TextMappingRefused, enable_text_source, read_text, replay_text_source,
                                             text_problems)
from kpi_extractor.sources.base import FilingRef

FIXTURES = Path(__file__).parent / "fixtures"
MAPPINGS = Path(__file__).resolve().parents[2] / "owner_sources"
PROVENANCE = {"by": "owner", "at": "2026-12-04", "accession": "synthetic", "document": "ex99.htm",
              "quote": "after booking $60.2 billion of orders"}


def source(**change) -> TextSource:
    return TextSource(**{"phrase": ["ai", "backlog", "after", "booking"], "unit_words": ["$", "billion"],
                         "provenance": PROVENANCE, **change})


def document(*sentences: str) -> Document:
    return Document("https://www.sec.gov/x.htm", blocks={f"P{i}": TextBlock(f"P{i}", text) for i, text in enumerate(sentences)})


def sentence(orders: str) -> str:
    return f"We ended the quarter with a record $90.1 billion AI backlog after booking {orders} of orders, each vetted."


# --- stored mappings ---------------------------------------------------------------------------------------------------

def test_every_stored_mapping_parses_as_before_and_gains_no_text_field():
    for path in sorted(MAPPINGS.glob("*.json")):
        if path.stem == "backfill_report":  # a report, not a mapping
            continue
        raw = json.loads(path.read_text())
        parsed, problem = parse_sources(raw)
        assert problem is None, path.stem
        dumped = parsed.model_dump(mode="json", exclude_none=True)
        assert all("text" not in line for line in dumped["lines"].values()), path.stem
        # NBIS's stored JSON does not round-trip byte for byte before this change either (its own float formatting).
        assert dumped == raw or path.stem == "NBIS", path.stem


def test_a_text_mapping_round_trips_and_has_a_versioned_reference():
    mapping = OwnerSources.model_validate({"lines": {"kpi.ai_orders": {"text": source().model_dump(mode="json")}}})
    text = mapping.line("kpi", "ai_orders").text
    assert text.schema_version == 2 and text.kind == "text" and text.scale == 1e9
    assert text_mapping_ref("kpi.ai_orders", text) == f"sources:v2:kpi.ai_orders@{text_rule_hash(text)[:16]}"
    # Provenance and replay are not the rule: changing who chose it leaves the reference as it is.
    assert text_rule_hash(source(provenance={**PROVENANCE, "by": "skill@1"})) == text_rule_hash(text)
    assert text_rule_hash(source(number=1)) != text_rule_hash(text)
    with pytest.raises(ValidationError):
        source(phrase=["AI", "backlog"])  # lower-case words only
    with pytest.raises(ValidationError):
        source(unit_words=["dollars"])


# --- reading a sentence ------------------------------------------------------------------------------------------------

def test_dells_release_sentence_is_read_exactly():
    """The real Dell Q3 FY2027 release in the fixtures: "...a record $132.3 billion AI backlog after booking $60.2
    billion of orders..." reads 60,200,000,000, exact, with its quote and offset."""
    html = gzip.open(FIXTURES / "dell_q3fy27_8k_ex991.htm.gz", "rt").read()
    got = read_text(parse_document(html, "https://www.sec.gov/x.htm"), source())
    assert got.found.status == ONE and got.found.value == 60_200_000_000.0 and str(got.exact) == "60200000000.0" == f"{got.exact:f}"
    quote, value = got.found.locator["quote"], got.found.locator["value_text"]
    assert value == "$60.2 billion" and quote[got.value_offset:got.value_offset + len(value)] == value
    assert quote.startswith("AI backlog after booking") and got.unit_words == ["$", "billion"]
    assert got.step == 1e8 and len(got.block_sha256) == 64


@pytest.mark.parametrize("text, why", [
    ("We booked orders this quarter.", "no sentence has the words"),
    (sentence("$60.2 million"), "unit or scale changed"),
    (sentence("— and $5 billion"), "a dash stands"),
])
def test_missing_or_changed_wording_gives_no_figure(text, why):
    got = read_text(document(text), source())
    assert got.found.status == NONE and why in got.found.reason


def test_two_sentences_with_the_words_are_ambiguous_and_read_nothing():
    got = read_text(document(sentence("$60.2 billion"), sentence("$61.0 billion")), source())
    assert got.found.status == NONE and "2 sentences" in got.found.reason


def test_a_sentence_pattern_and_a_later_figure_narrow_the_reading():
    doc = document(sentence("$60.2 billion"), "Our AI backlog after booking rose in Europe to $3.0 billion and $4.5 billion.")
    assert read_text(doc, source(sentence=r"vetted")).found.value == 60_200_000_000.0
    assert read_text(doc, source(sentence=r"Europe", number=1)).found.value == 4_500_000_000.0


def test_text_checks_for_the_line():
    assert text_problems({"kpi_label": "AI orders", "unit": "currency"}, source()) == []
    assert "per-share" in text_problems({"kpi_label": "AI orders", "unit": "currency"},
                                        source(phrase=["earnings", "per", "share", "of"]))[0]
    assert "percent" in text_problems({"kpi_label": "Margin", "unit": "percent"}, source())[0]


# --- replay and enabling -----------------------------------------------------------------------------------------------

def stored(period: str, value: float) -> dict:
    return {"fiscal_year": "2026", "fiscal_period": period, "value": value}


def test_a_replay_with_no_wrong_reading_enables_the_mapping():
    history = [(stored("Q1", 41.5e9), document(sentence("$41.5 billion"))),
               (stored("Q2", 60.2e9), document(sentence("$60.2 billion"))),
               (stored("Q3", 12e9), None)]  # an unreadable quarter is a gap, not an error
    replay = replay_text_source(source(), history, code_version="test", at="2026-12-04")
    assert replay.passed and replay.matched == 2 and replay.wrong == [] and replay.gaps[0].startswith("Q3 2026")
    enabled = enable_text_source(source(), replay)
    assert enabled.enabled and enabled.replay == replay


def test_a_wrong_reading_or_too_few_right_ones_never_enables_it():
    wrong = replay_text_source(source(), [(stored("Q1", 41.5e9), document(sentence("$41.5 billion"))),
                                          (stored("Q2", 60.0e9), document(sentence("$60.2 billion")))], code_version="t")
    assert not wrong.passed and "read '$60.2 billion'" in wrong.wrong[0]
    with pytest.raises(TextMappingRefused, match="did not pass"):
        enable_text_source(source(), wrong)
    one = replay_text_source(source(), [(stored("Q1", 41.5e9), document(sentence("$41.5 billion")))], code_version="t")
    with pytest.raises(TextMappingRefused, match="at least 2"):
        enable_text_source(source(), one)


def test_a_replay_of_another_rule_or_an_enabled_flag_without_one_is_refused():
    history = [(stored(p, 41.5e9), document(sentence("$41.5 billion"))) for p in ("Q1", "Q2")]
    replay = replay_text_source(source(), history, code_version="t")
    with pytest.raises(TextMappingRefused, match="another reading rule"):
        enable_text_source(source(number=1), replay)
    with pytest.raises(ValidationError, match="passing replay"):
        source(enabled=True)
    with pytest.raises(ValidationError, match="passing replay"):
        source(enabled=True, replay=replay_text_source(source(), history[:1], code_version="t").model_dump())
    # Stored JSON switched on by hand does not parse: the refresh then reads every line by hand, never this one by code.
    _, problem = parse_sources({"lines": {"kpi.ai_orders": {"text": {**source().model_dump(), "enabled": True}}}})
    assert problem is not None


# --- the owner refresh -------------------------------------------------------------------------------------------------

def _row(period: str, end: str, value: float, decision: str | None = "confirmed") -> dict:
    return {"symbol": "FAKE", "group_key": "kpi_operating", "kpi_key": "ai_orders", "fiscal_year": "2026",
            "fiscal_period": period, "period_end": end, "group_label": "Operating Metrics", "group_kind": "metric",
            "group_order": 0, "kpi_label": "AI orders", "kpi_order": 0, "unit": "currency", "currency": "USD",
            "value": value, "method": "manual", "validation_status": "verified", "owner_decision": decision,
            "source_accession": f"acc-{period}", "source_url": "https://www.sec.gov/a.htm"}


def _release(accession="acc-2026Q3", end=date(2026, 9, 30)) -> FilingRef:
    return FilingRef(accession, "8-K", date(2026, 10, 28), "earnings_release", f"https://www.sec.gov/{accession}.htm",
                     period_end=end)


def _enabled() -> TextSource:
    history = [(stored("Q1", 41.5e9), document(sentence("$41.5 billion"))),
               (stored("Q2", 60.2e9), document(sentence("$60.2 billion")))]
    return enable_text_source(source(), replay_text_source(source(), history, code_version="test"))


def _plan(text: TextSource | None, release_text: str, values=None):
    sources = {"lines": {"kpi_operating.ai_orders": {"text": text.model_dump(mode="json")} if text else
                         {"hand": "the AI orders are a sentence in the CEO's comment"}},
               "groups": {"kpi_operating": {"fy_rows": False}}}
    values = values or [_row("Q1", "2026-03-31", 41.5e9), _row("Q2", "2026-06-30", 60.2e9)]
    refresh = OwnerRefresh("FAKE", {"model": "owner", "version": 3, "sources": sources}, values, {},
                           facts=lambda ref: None, document=lambda ref: document(release_text))
    return refresh.plan([], [_release()])


def test_an_enabled_text_line_gets_its_new_quarter_by_code():
    plan = _plan(_enabled(), sentence("$70.4 billion"))
    (row,) = plan.rows
    assert (row["fiscal_period"], row["value"], row["validation_status"]) == ("Q3", 70_400_000_000.0, "verified")
    assert "no AI" in row["notes"][0] and row["locator"]["value_text"] == "$70.4 billion"
    assert row["locator"]["quote"].startswith("AI backlog after booking") and plan.hand == []


def test_a_mapping_not_enabled_leaves_the_line_to_the_hand_queue():
    plan = _plan(source(), sentence("$70.4 billion"))
    assert plan.rows == [] and [(h.kind, "not enabled" in h.reason) for h in plan.hand] == [("hand", True)]
    assert _plan(None, sentence("$70.4 billion")).rows == []  # a hand line, as always


@pytest.mark.parametrize("text", [sentence("$70.4 million"), "Orders were strong.",
                                  sentence("$70.4 billion") + " " + sentence("$1.0 billion")])
def test_changed_or_ambiguous_wording_is_held_for_the_owner_never_guessed(text):
    plan = _plan(_enabled(), text)
    assert plan.rows == [] and [h.kind for h in plan.hand] == ["missing"]


def test_an_owner_decided_figure_is_never_overwritten():
    values = [_row("Q1", "2026-03-31", 41.5e9), _row("Q2", "2026-06-30", 60.2e9), _row("Q3", "2026-09-30", 70.0e9)]
    plan = _plan(_enabled(), sentence("$70.4 billion"), values)
    assert plan.rows == []
    assert [h.kind for h in plan.hand] == ["differs"] and "owner-decided figure is 70,000,000,000" in plan.hand[0].reason


def test_the_source_deriver_keeps_a_text_mapping():
    from kpi_extractor.owner.derive import derive_line
    from kpi_extractor.owner.refresh import OwnerLine
    line = OwnerLine("kpi_operating", "ai_orders", _row("Q2", "2026-06-30", 60.2e9), date(2026, 6, 30))
    kept = derive_line(line, [], [], LineMapping(text=_enabled()))
    assert kept.mapping is not None and kept.mapping.text == _enabled()


# --- the period guard (additive, schema version 2) ---------------------------------------------------------------------

def test_a_period_guard_refuses_a_sentence_from_another_periods_release():
    guarded = source(period_words=["{quarter} quarter", "fiscal {fy}"])
    right = "In the third quarter of fiscal 2027, " + sentence("$60.2 billion")
    wrong = "In the second quarter of fiscal 2027, " + sentence("$55.0 billion")
    got = read_text(document(right), guarded, ("2027", "Q3"))
    assert got.found.status == ONE and got.exact == 60_200_000_000
    refused = read_text(document(wrong), guarded, ("2027", "Q3"))
    assert refused.found.status == NONE and "another period" in refused.found.reason
    assert "needs the quarter" in read_text(document(right), guarded).found.reason      # no period: nothing read
    in_document = source(period_words=["Q{q} FY{yy}"], period_scope="document")
    assert read_text(document("Results for Q3 FY27", sentence("$60.2 billion")), in_document, ("2027", "Q3")).found.status == ONE
    assert read_text(document("Results for Q2 FY27", sentence("$60.2 billion")), in_document, ("2027", "Q3")).found.status == NONE


def test_the_guard_is_part_of_the_rule_only_when_set_and_the_replay_reads_each_quarters_period():
    assert text_rule_hash(source()) == text_rule_hash(source(period_scope="document"))    # unset: hash as before
    guarded = source(period_words=["{quarter} quarter"])
    assert text_rule_hash(guarded) != text_rule_hash(source())
    with pytest.raises(ValidationError):
        source(period_words=["{month} 2027"])
    history = [({"fiscal_year": "2027", "fiscal_period": period, "value": 60.2e9},
                document(f"In the {word} quarter, " + sentence("$60.2 billion"))) for period, word in (("Q2", "third"),
                                                                                                    ("Q3", "third"))]
    replay = replay_text_source(guarded, history, code_version="t", at="2026-12-05")
    assert (replay.matched, len(replay.gaps), replay.rule) == (1, 1, text_rule_hash(guarded))
