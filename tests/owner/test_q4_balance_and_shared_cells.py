"""Two fourth-quarter holds that were no finding (HEICO's FY 2026 10-K, 2026-12-17). A balance read from a sentence gets its
fourth quarter from the annual report's sentence, which states the year-end figure; and lines that read one cell are
compared on a period both store, not each on its newest row."""
from datetime import date
from types import SimpleNamespace

from kpi_extractor.owner.periods import _Docs
from kpi_extractor.owner.sources import LineMapping
from kpi_extractor.owner.text_source import text_readings
from kpi_extractor.owner.validate import same_period_rows
from kpi_extractor.sources.base import FilingRef

from kpi_extractor.owner.text_source import enable_text_source, replay_text_source
from tests.owner.test_text_source import document, sentence, source, stored


def _ten_k() -> FilingRef:
    return FilingRef("acc-10K", "10-K", date(2026, 12, 17), "periodic_report", "https://www.sec.gov/k.htm",
                     period_end=date(2026, 10, 31))


def _reads(balance: bool) -> list:
    rule = source(document="report")
    history = [(stored("Q1", 41.5e9), document(sentence("$41.5 billion"))),
               (stored("Q2", 60.2e9), document(sentence("$60.2 billion")))]
    text = enable_text_source(rule, replay_text_source(rule, history, code_version="test"))
    mapping = LineMapping(text=text, balance=balance)
    return text_readings(mapping, _Docs(report=_ten_k()), "report", lambda source, ref, origin: ("read", ref.accession))


def test_a_balance_sentence_in_the_annual_report_is_read_for_the_fourth_quarter():
    assert _reads(balance=True) == [("read", "acc-10K")]


def test_a_flow_sentence_in_the_annual_report_still_gives_no_fourth_quarter():
    [reading] = _reads(balance=False)
    assert reading.found.status == "none" and "gives the year" in reading.found.reason


def _row(kpi, period, end, value):
    return {"group_key": "segments", "kpi_key": kpi, "fiscal_year": "2026", "fiscal_period": period, "period_end": end,
            "value": value, "owner_decision": "confirmed"}


def _line(kpi, template):
    return SimpleNamespace(group="segments", kpi=kpi, template=template)


def test_lines_reading_one_cell_are_compared_on_a_period_both_store():
    values = [_row("s_elim", "Q3", "2026-07-31", -18.2), _row("p_elim", "Q3", "2026-07-31", -18.2),
              _row("s_elim", "Q4", "2026-10-31", -14.6)]
    mine, theirs = same_period_rows(values, _line("s_elim", values[2]), _line("p_elim", values[1]))
    assert (mine["fiscal_period"], theirs["fiscal_period"]) == ("Q3", "Q3") and mine["value"] == theirs["value"]


def test_with_no_common_period_the_newest_rows_are_compared():
    values = [_row("s_elim", "Q4", "2026-10-31", -14.6), _row("p_elim", "Q3", "2026-07-31", -18.2)]
    mine, theirs = same_period_rows(values, _line("s_elim", values[0]), _line("p_elim", values[1]))
    assert (mine["value"], theirs["value"]) == (-14.6, -18.2)
