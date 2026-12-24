"""Willis Towers Watson, December 2026: the percent column beside a table's dated amounts, an instant fact whose empty
period_end is NaN, and "Years EndedDecember 31," run together."""
from datetime import date

import pandas as pd
import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import NONE, ONE, _duration, facts_of, resolve_table, resolve_xbrl
from kpi_extractor.owner.sources import TableSource, XbrlSource

END = date(2026, 9, 30)
SOURCE = TableSource(anchor="Components of Revenue Change", section="Risk & Broking", row="Total", unit="percent",
                     column_header=r"Organic\s+Change")


def components(duration, organic, others=()):
    rows = [["", f"{duration} September 30,", "", "As Reported", "Components of Revenue Change", "", *["" for _ in others]],
            ["", "", "", "", "Constant Currency", "Organic", *["" for _ in others]],
            ["", "2026", "2025", "% Change", "Change", "Change", *others],
            ["Risk & Broking", "", "", "", "", "", *["" for _ in others]],
            ["Revenue excluding interest income", "$1,061", "$979", "8%", "8%", "5%", *["1" for _ in others]],
            ["Total", "1,087", "1,007", "8%", "8%", organic, *["1" for _ in others]]]
    return Table(duration, "REVENUE", rows)


def read(tables, source=SOURCE, end=END, duration="quarter"):
    return resolve_table(Document("https://www.sec.gov/x.htm", tables={t.id: t for t in tables}), source, end, duration)


def test_the_change_is_read_from_the_table_of_the_period():
    found = read([components("Three Months Ended", "6%"), components("Nine Months Ended", "4%")])
    assert (found.status, found.value) == (ONE, 6.0)


def test_another_periods_table_alone_gives_nothing():
    assert read([components("Nine Months Ended", "4%")]).status == NONE
    assert read([components("Three Months Ended", "6%")], end=date(2026, 12, 31)).status == NONE


def test_the_change_is_never_the_year_ago_quarters():
    assert read([components("Three Months Ended", "6%")], end=date(2025, 9, 30)).status == NONE


def test_a_table_of_two_durations_leaves_the_change_open():
    table = components("Three Months Ended", "6%", others=("Nine Months Ended September 30, 2026",))
    assert read([table]).status == NONE


def test_an_amount_line_never_takes_an_undated_column():
    source = SOURCE.model_copy(update={"unit": "amount"})
    assert read([components("Three Months Ended", "6")], source).status == NONE


@pytest.mark.parametrize("empty", [float("nan"), None])
def test_an_instant_fact_keeps_its_date(empty):
    frame = pd.DataFrame([{"concept": "us-gaap:RevenueRemainingPerformanceObligation", "numeric_value": 1648e6,
                           "period_start": empty, "period_end": empty, "period_instant": "2026-09-30", "unit_ref": "usd"},
                          {"concept": "us-gaap:Revenues", "numeric_value": 2460e6, "period_start": "2026-07-01",
                           "period_end": "2026-09-30", "period_instant": empty, "unit_ref": "usd"}])
    facts = facts_of(frame)
    assert [(fact.start, fact.end) for fact in facts] == [(None, END), (date(2026, 7, 1), END)]
    source = XbrlSource(concepts=["RevenueRemainingPerformanceObligation"], instant=True)
    assert resolve_xbrl(facts, source, END, "quarter").value == 1648e6


def test_a_year_caption_run_together_with_its_date_is_a_year():
    assert _duration("Years EndedDecember 31,") == "fy"
    assert _duration("Three Months EndedDecember 31,") == "quarter"
