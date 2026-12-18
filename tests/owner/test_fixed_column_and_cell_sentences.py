"""A fixed-column source has no year-ago figure to compare (NKE's currency-neutral growth column, Q2 FY2027), and a sentence
held in a one-cell table is read like a paragraph (Accenture's Q1 FY2027 bookings)."""
from datetime import date
from types import SimpleNamespace

from kpi_extractor.documents.document import Document, Table, TextBlock
from kpi_extractor.owner.periods import Period
from kpi_extractor.owner.restated import RestatedComparatives
from kpi_extractor.owner.sources import OwnerSources, TableSource
from kpi_extractor.owner.text_source import read_text

from tests.owner.test_text_source import source


class _Refresh(RestatedComparatives):
    def __init__(self, column):
        self.sources = OwnerSources()
        self.values = [{"group_key": "kpi_operating", "kpi_key": "cn_na", "fiscal_year": "2026", "fiscal_period": "Q2",
                        "value": 9.0, "period_end": "2025-11-30"}]
        self.read_calls = 0
        self.column = column

    def _read(self, *args):
        self.read_calls += 1
        return SimpleNamespace(found=SimpleNamespace(status="one", value=-8.0), scale=1.0)


def _restated(column):
    refresh = _Refresh(column)
    reading = SimpleNamespace(ref=SimpleNamespace(form="8-K", accession="acc"), origin="release",
                              source=TableSource(anchor="DIVISIONAL", row="North America", unit="percent", column=column))
    line = SimpleNamespace(group="kpi_operating", kpi="cn_na")
    reasons = refresh._restated(Period("2027", "Q2", date(2026, 11, 30)), {"kpi_operating.cn_na": line},
                                {"kpi_operating.cn_na": reading}, "quarter")
    return reasons, refresh.read_calls


def test_a_fixed_column_is_not_read_for_a_year_ago_figure():
    assert _restated(column=4) == ([], 0)


def test_a_dated_column_still_finds_a_restated_year_ago_figure():
    reasons, calls = _restated(column=None)
    assert calls == 1 and reasons and "restates Q2 2026" in reasons[0]


def test_a_sentence_in_a_one_cell_table_is_read():
    text = "We ended the quarter with a record $90.1 billion AI backlog after booking $70.4 billion of orders, each vetted."
    document = Document("https://www.sec.gov/x.htm", tables={"T1": Table("T1", "", [[text]])},
                        blocks={"P0": TextBlock("P0", "Results for the quarter.")})
    found = read_text(document, source()).found
    assert (found.status, found.value) == ("one", 70.4e9)
