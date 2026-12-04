"""XBRL evidence: a fact read with its context, unit and decimals, and reopened in the document's bytes."""
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from kpi_extractor.evidence import XbrlLocator, evidence_problem
from kpi_extractor.sources.documents import SourceDocument
from kpi_extractor.xbrl.evidence import (confirm_in_document, fact_from_frame_row, facts_in, reopen_xbrl, xbrl_evidence)
from kpi_extractor.evals.local_paths import sources_dir

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "inline_xbrl_small.htm"
RAW = FIXTURE.read_bytes()
AMERICAS = {"srt:ConsolidationItemsAxis": "us-gaap:OperatingSegmentsMember",
            "us-gaap:StatementBusinessSegmentsAxis": "ex:AmericasSegmentMember"}


def source(raw: bytes = RAW) -> SourceDocument:
    return SourceDocument.from_bytes(raw, company_id="co_test", cik="123456", accession="0000123456-26-000001",
                                     document="ex-20260630.htm", document_type="10-Q", form="10-Q", url="https://example.test/ex.htm",
                                     capture="fixture", disclosed_at="2026-07-30T21:05:00Z", disclosed_precision="second",
                                     disclosed_basis="edgar_acceptance")


def fact(fact_id: str):
    return next(f for f in facts_in(RAW) if f.fact_id == fact_id)


def test_a_fact_carries_its_context_unit_decimals_and_inline_attributes():
    americas = fact("f-2")
    assert americas.concept == "us-gaap:OperatingIncomeLoss"
    assert americas.dimensions == AMERICAS
    assert americas.period == {"start": "2026-04-01", "end": "2026-06-30"}
    assert (americas.context_ref, americas.unit_ref, americas.unit, americas.decimals) == ("c-2", "usd", "iso4217:USD", "-6")
    assert americas.entity == "123456" and americas.printed_text == "21,701"
    assert americas.ix == {"scale": "6", "sign": None, "format": "ixt:num-dot-decimal"}
    assert fact("f-5").ix["sign"] == "-" and fact("f-5").unit == "iso4217:EUR"
    assert fact("f-6").period == {"instant": "2026-06-30"} and fact("f-6").unit == "shares" and fact("f-6").decimals == "INF"
    assert fact("f-7").unit == "iso4217:USD/shares"


def test_reopened_in_the_registered_bytes_it_is_reproducible_and_valid():
    evidence = xbrl_evidence(fact("f-2"), source(), RAW)
    assert evidence.completeness == "reproducible" and evidence.verification.reopened_text == "21,701"
    payload = evidence.payload()
    assert evidence_problem(payload) is None
    assert payload["source_published_at"] == "2026-07-30T21:05:00Z" and payload["source_published_precision"] == "second"
    assert payload["locator"]["dimensions"] == AMERICAS and "ingested_at" not in payload


def test_without_the_bytes_or_with_other_bytes_it_is_partial():
    assert xbrl_evidence(fact("f-2"), source(), None).completeness == "partial"
    assert xbrl_evidence(fact("f-2"), None, RAW).completeness == "partial"
    other = RAW.replace(b">21,701<", b">21,702<", 1)
    changed = xbrl_evidence(fact("f-2"), source(), other)  # bytes whose hash is not the registered one
    assert changed.completeness == "partial" and changed.verification is None
    assert evidence_problem(changed.payload()) is None  # a partial record is still a well-formed one


def test_the_same_value_in_another_period_or_member_is_never_taken_for_the_fact():
    americas, prior, europe = fact("f-2"), fact("f-3"), fact("f-4")
    assert americas.printed_text == prior.printed_text == "21,701"
    locator = americas.locator()
    assert reopen_xbrl(locator, RAW) == "21,701"
    assert reopen_xbrl(replace(locator, period=prior.period), RAW) is None
    assert reopen_xbrl(replace(locator, dimensions=europe.dimensions), RAW) is None
    assert reopen_xbrl(replace(locator, dimensions={}), RAW) is None
    assert reopen_xbrl(replace(locator, context_ref="c-4"), RAW) is None
    assert reopen_xbrl(replace(prior.locator(), context_ref="c-4", fact_id="f-3"), RAW) == "21,701"


@pytest.mark.parametrize("change", [{"unit_ref": "eur", "unit": "iso4217:EUR"}, {"unit": "iso4217:EUR"}, {"decimals": "-3"},
                                    {"concept": "us-gaap:Revenues"}, {"entity": "999"}, {"fact_id": "f-4"},
                                    {"ix": {"scale": "3", "sign": None, "format": "ixt:num-dot-decimal"}},
                                    {"ix": {"scale": "6", "sign": "-", "format": "ixt:num-dot-decimal"}}])
def test_a_mismatch_in_unit_decimals_concept_entity_id_or_ix_finds_nothing(change):
    assert reopen_xbrl(replace(fact("f-2").locator(), **change), RAW) is None


def test_repeated_facts_with_the_same_text_are_one_and_conflicting_ones_need_an_id():
    assert reopen_xbrl(fact("f-6").locator(), RAW) == "1,000"
    revenue = fact("f-9").locator()
    assert revenue.fact_id == "f-9" and reopen_xbrl(revenue, RAW) == "10"
    assert reopen_xbrl(replace(revenue, fact_id=None), RAW) is None  # two printings, no id: ambiguous
    assert reopen_xbrl(replace(revenue, fact_id="f-10"), RAW) == "11"


def test_an_unreadable_document_finds_nothing():
    assert reopen_xbrl(fact("f-2").locator(), b"") is None
    assert reopen_xbrl(fact("f-2").locator(), b"not xml at all") is None


def test_an_instance_document_is_read_by_value_text():
    instance = (b'<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:us-gaap="http://fasb.org/us-gaap/2025" '
                b'xmlns:iso4217="http://www.xbrl.org/2003/iso4217"><xbrli:context id="d1"><xbrli:entity>'
                b'<xbrli:identifier scheme="http://www.sec.gov/CIK">0000123456</xbrli:identifier></xbrli:entity><xbrli:period>'
                b'<xbrli:startDate>2026-01-01</xbrli:startDate><xbrli:endDate>2026-03-31</xbrli:endDate></xbrli:period></xbrli:context>'
                b'<xbrli:unit id="u"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>'
                b'<us-gaap:Revenues contextRef="d1" unitRef="u" decimals="-3" id="i1">1234000</us-gaap:Revenues></xbrli:xbrl>')
    [found] = list(facts_in(instance))
    assert (found.concept, found.printed_text, found.ix, found.decimals) == ("us-gaap:Revenues", "1234000", None, "-3")
    assert reopen_xbrl(found.locator(), instance) == "1234000"


def test_a_frame_row_is_confirmed_against_the_documents_own_context():
    row = {"concept": "us-gaap:OperatingIncomeLoss", "context_ref": "c-2", "unit_ref": "usd", "currency": "USD", "decimals": -6,
           "value": "21701000000", "period_type": "duration", "period_start": "2026-04-01", "period_end": "2026-06-30",
           "entity_identifier": "0000123456", "fact_id": "f-2",
           "dim_us-gaap_StatementBusinessSegmentsAxis": "ex:AmericasSegmentMember", "dim_srt_ConsolidationItemsAxis": "us-gaap:OperatingSegmentsMember",
           "dim_srt_ProductOrServiceAxis": float("nan")}
    framed = fact_from_frame_row(row)
    assert framed.dimensions == AMERICAS and framed.decimals == "-6" and framed.unit == "iso4217:USD"
    assert framed.printed_text == "21701000000" and xbrl_evidence(framed, source(), RAW).completeness == "partial"  # not printed
    confirmed = confirm_in_document(framed, RAW)
    assert confirmed.printed_text == "21,701" and confirmed.ix["scale"] == "6"
    assert xbrl_evidence(confirmed, source(), RAW).completeness == "reproducible"
    wrong = dict(row, **{"dim_us-gaap_StatementBusinessSegmentsAxis": "ex:EuropeSegmentMember"})
    assert confirm_in_document(fact_from_frame_row(wrong), RAW) is None
    assert confirm_in_document(fact_from_frame_row(dict(row, period_start="2025-04-01", period_end="2025-06-30")), RAW) is None
    assert fact_from_frame_row({"concept": "us-gaap:Revenues"}) is None


APPLE = sources_dir() / "320193" / "0000320193-26-000020" / "aapl-20260627.htm"


@pytest.mark.skipif(not APPLE.exists(), reason="the Apple 10-Q is not in the shared source cache")
def test_apple_americas_operating_income_from_the_real_filing():
    raw = APPLE.read_bytes()
    document = SourceDocument.from_bytes(raw, company_id="co_aapl", cik="320193", accession="0000320193-26-000020",
                                         document="aapl-20260627.htm", document_type="10-Q", form="10-Q",
                                         url="https://www.sec.gov/Archives/edgar/data/320193/000032019326000020/aapl-20260627.htm",
                                         capture="download")
    found = [f for f in facts_in(raw) if f.concept == "us-gaap:OperatingIncomeLoss"
             and f.dimensions.get("us-gaap:StatementBusinessSegmentsAxis") == "aapl:AmericasSegmentMember"
             and f.period == {"start": "2026-03-29", "end": "2026-06-27"}]
    assert len(found) == 1 and found[0].printed_text == "21,701" and found[0].unit == "iso4217:USD"
    evidence = xbrl_evidence(found[0], document, raw)
    assert evidence.completeness == "reproducible" and evidence_problem(evidence.payload()) is None
    assert evidence.verification.reopened_text == "21,701" and evidence.locator.entity == "320193"
    assert json.dumps(evidence.payload())  # serializable as the request carries it
