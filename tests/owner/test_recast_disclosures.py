"""Recast 8-Ks for an owner-built company (sources/nonroutine.py `recast_filings`, owner/disclosures.py): an Item 7.01 or
8.01 filing whose exhibit recasts reported history is selected on its own evidence and queued for the owner's basis
check, once; other 7.01/8.01 filings are not read. Campbell's segment recast (8-K 0000016732-26-000044, Item 7.01,
EX-99.1 exhibit991segmentrecastfro.htm) was recorded as not needed and never looked at (2026-12-09)."""
from datetime import date
from types import SimpleNamespace

from kpi_extractor.owner.disclosures import recast_checks
from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.sources.base import FilingRef
from kpi_extractor.sources.nonroutine import recast_filings, supporting_items

from tests.owner.test_owner_refresh import SOURCES, _owner_row, _stored


def _exhibit(document, description="EX-99.1", text=""):
    return SimpleNamespace(document_type="EX-99.1", document=document, description=description, text=text,
                           url=f"https://www.sec.gov/{document}")


def _filing(accession, items, *exhibits, form="8-K"):
    return SimpleNamespace(accession_no=accession, form=form, items=items, filing_date=date(2026, 12, 9), exhibits=exhibits)


def _select(*filings):
    return recast_filings(filings, lambda filing: list(filing.exhibits), lambda exhibit: exhibit.text)


def test_only_7_01_and_8_01_filings_whose_exhibit_recasts_history_are_selected():
    found = _select(
        _filing("recast-name", "7.01,9.01", _exhibit("exhibit991segmentrecastfro.htm")),
        _filing("recast-text", "8.01,9.01", _exhibit("ex991.htm", text="<p>Segment Information Recast for Change in "
                                                                        "Segments (millions)</p>")),
        _filing("retro", "7.01,9.01", _exhibit("ex991.htm", text="amounts have been retrospectively adjusted")),
        _filing("deck", "7.01,9.01", _exhibit("investorpresentation.htm", text="Investor day: our strategy")),
        _filing("results", "2.02,7.01,9.01", _exhibit("pressrelease-recast.htm")),
        _filing("officers", "5.02,9.01", _exhibit("ex991-recast.htm")),
        _filing("no-exhibits", "7.01", _exhibit("ex991-recast.htm")))
    assert [ref.accession for ref in found] == ["recast-name", "recast-text", "retro"]
    assert found[0].role == "earnings_release" and not found[0].confirmed
    assert found[0].source_url.endswith("exhibit991segmentrecastfro.htm")


def test_supporting_items_is_the_one_rule_for_7_01_and_8_01_filings():
    assert supporting_items("8-K", "7.01,9.01") == {"7.01"}
    assert supporting_items("8-K/A", ("8.01", "9.01")) == {"8.01"}
    assert not supporting_items("8-K", "2.02,7.01,9.01") and not supporting_items("8-K", "7.01")
    assert not supporting_items("6-K", "7.01,9.01")


def _refresh(values):
    return OwnerRefresh("FAKE", {"model": "owner", "version": 3, "sources": SOURCES}, values, {},
                        facts=lambda ref: None, document=lambda ref: None)


def _recast(filed=date(2026, 12, 9)):
    return FilingRef("acc-recast", "8-K", filed, "earnings_release", "https://www.sec.gov/ex991.htm",
                     exhibits=[_exhibit("exhibit991segmentrecastfro.htm")], confirmed=False)


def test_a_recast_naming_a_tables_lines_queues_that_table_for_the_owner():
    hand, outcomes = recast_checks(_refresh(_stored()), [(_recast(), "<td>Alpha</td><td>Beta &amp; Co</td> recast")])
    assert [(h.group_key, h.kind, h.fiscal_period, h.accession) for h in hand] == [("segments", "basis", "", "acc-recast")]
    assert "exhibit991segmentrecastfro.htm" in hand[0].reason
    assert [(o.ref.accession, o.status) for o in outcomes] == [("acc-recast", "needs_review")]


def test_a_table_the_owner_decided_with_the_recast_public_is_not_asked_again():
    # The owner confirmed a figure read from a filing filed the day of the recast (Campbell's Q1 FY2027 10-Q).
    values = _stored() + [_owner_row("segments", "alpha", "2026", "Q3", "2026-09-30", 700.0, filed_at="2026-12-09")]
    hand, outcomes = recast_checks(_refresh(values), [(_recast(), "Alpha and Beta, recast")])
    assert not hand and [(o.status, o.notes[-1]) for o in outcomes] == [
        ("processed", "already decided by the owner after it: segments")]


def test_a_recast_naming_no_line_is_queued_for_the_company():
    hand, outcomes = recast_checks(_refresh(_stored()), [(_recast(), "Gamma recast")])
    assert [(h.group_key, h.kind) for h in hand] == [("", "basis")] and outcomes[0].status == "needs_review"
