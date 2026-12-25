"""What a release's metrics wait for (Synchrony), and a line its owner keeps by year alone, read from the 10-K's sentence
(Teledyne)."""
from datetime import date

from kpi_extractor.documents.document import Document, Table, TextBlock
from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.owner.sources import TextReplay, TextSource, text_rule_hash
from kpi_extractor.owner.text_source import enable_text_source
from kpi_extractor.sources.base import FilingRef
from tests.owner.test_owner_refresh import _owner_row, _report

RELEASE = FilingRef("acc-8k", "8-K", date(2026, 10, 20), "earnings_release", "https://www.sec.gov/r.htm", period_end=date(2026, 9, 30))
QUARTERS = [("2025", "Q4", "2025-12-31"), ("2026", "Q1", "2026-03-31"), ("2026", "Q2", "2026-06-30")]


def cell(row):
    return {"kind": "table", "anchor": "Metrics", "row": row, "scale": 1.0}


def release_document(ref):
    rows = [["", "Quarter Ended"], ["", "Sep 30, 2026"], ["Volume", "120"], ["Total", "120"]]
    return Document(ref.source_url, tables={"T1": Table("T1", "Metrics", rows)}) if ref is RELEASE else None


def plan_of_release(groups):
    rows = [_owner_row("kpi_operating", kpi, *quarter, 100.0, kind="metric") for quarter in QUARTERS for kpi in ("volume", "deposits")]
    sources = {"lines": {"kpi_operating.volume": {"release": cell("Volume")},
                         "kpi_operating.deposits": {"report": cell("Deposits")}}, "groups": groups}
    return OwnerRefresh("FAKE", {"model": "owner", "version": 1, "sources": sources}, rows, {}, facts=lambda ref: None,
                        document=release_document).plan([], [RELEASE])


def test_a_releases_metric_stands_while_another_waits_for_the_report():
    row, = plan_of_release({}).rows
    assert (row["kpi_key"], row["value"], row["validation_status"]) == ("volume", 120.0, "verified")


def test_a_table_with_a_total_is_still_held_until_its_lines_are_all_read():
    row, = plan_of_release({"kpi_operating": {"release_total": cell("Total")}}).rows
    assert row["validation_status"] == "needs_review" and "come with the report" in row["notes"][-1]


# --- a line kept by year ----------------------------------------------------------------------------------------------

ANNUAL = _report("acc-10k", date(2026, 12, 31), "10-K", date(2027, 2, 20))


def yearly_plan(words, kept_by_quarter=False):
    source = TextSource(document="report", phrase=["in", "{fy}", "approximately"], unit_words=["%"], unit="percent",
                        provenance={"by": "test", "at": "2026-12-25", "quote": "In 2025, approximately 81%"})
    source = enable_text_source(source, TextReplay(at="2026-12-25", code_version="test", rule=text_rule_hash(source), quarters=2, matched=2))
    share = {"kind": "metric", "unit": "percent"}
    rows = [_owner_row("kpi_operating", "backlog", "2026", "Q3", "2026-09-30", 50.0, kind="metric")]
    rows += [_owner_row("kpi_operating", "share", str(y), "FY", f"{y}-12-31", 80.0, **share) for y in (2024, 2025)]
    if kept_by_quarter:
        rows.append(_owner_row("kpi_operating", "share", "2026", "Q3", "2026-09-30", 80.0, **share))
    sources = {"lines": {"kpi_operating.share": {"text": source.model_dump(mode="json")}}}
    document = Document(ANNUAL.source_url, blocks={"B1": TextBlock("B1", words)})
    plan = OwnerRefresh("FAKE", {"model": "owner", "version": 1, "sources": sources}, rows, {}, facts=lambda ref: None,
                        document=lambda ref: document).plan([ANNUAL], [])
    return {(r["fiscal_year"], r["fiscal_period"]): r["value"] for r in plan.rows if r["kpi_key"] == "share"}, plan


def test_a_line_kept_by_year_is_read_from_the_annual_reports_sentence():
    read, plan = yearly_plan("In 2026, approximately 83% of our contracts were fixed-price.")
    assert read == {("2026", "FY"): 83.0} and not [h for h in plan.hand if h.kpi_key == "share"]


def test_last_years_sentence_or_none_goes_to_the_hand_queue():
    read, plan = yearly_plan("In 2025, approximately 81% of our contracts were fixed-price.")
    assert not read and [(h.fiscal_period, h.kind) for h in plan.hand if h.kpi_key == "share"] == [("FY", "missing")]


def test_a_quarterly_lines_annual_sentence_is_not_taken_for_its_year():
    assert yearly_plan("In 2026, approximately 83% of our contracts were fixed-price.", kept_by_quarter=True)[0] == {}
