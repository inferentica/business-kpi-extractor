"""Owner and manual readings produce the same typed evidence as the automated readers (acceptance P2-05): the same
cell read by a reader and chosen by the owner gives two records that both pass the contract check and differ only in
who read it. A note alone is never evidence, and never reproducible."""
import gzip
from dataclasses import replace
from pathlib import Path

import pytest

from kpi_extractor.documents.document import parse_document
from kpi_extractor.evidence import evidence_problem
from kpi_extractor.ops import publication as p
from kpi_extractor.owner.evidence import OwnerEvidenceError, owner_evidence, text_locator
from kpi_extractor.owner.sources import TextSource, text_mapping_ref
from kpi_extractor.owner.text_source import read_text
from tests.ops.test_publication_v2 import fixture, observation, registration, typed

PROVENANCE = {"by": "owner", "at": "2026-12-04", "quote": "after booking $60.2 billion of orders"}


def automated():
    return typed(fixture("valid_table"))


def manual(**kw):
    reading = automated()
    args = {"document": registration(), "printed_text": reading.printed_text, "reader_version": "quotiva-manual-stock@test",
            "config": {"skill": "quotiva-manual-stock"}, "reopened_text": reading.printed_text,
            "unit_text": reading.unit_text, "scale_text": reading.scale_text, **kw}
    return owner_evidence(reading.locator, **args)


def test_a_manual_reading_and_an_automated_one_of_the_same_cell_differ_only_in_who_read_it():
    machine, owner = automated().payload(), manual(mapping_ref="sources:v2:segments.europe@0123456789abcdef").payload()
    assert evidence_problem(machine) is None and evidence_problem(owner) is None
    differing = {key for key in machine.keys() | owner.keys() if machine.get(key) != owner.get(key)}
    assert differing == {"reader", "reader_version", "reader_config", "mapping_ref", "verification"}
    assert owner["reader"] == "owner" and owner["completeness"] == machine["completeness"] == "reproducible"
    assert owner["verification"]["reopened_text"] == machine["verification"]["reopened_text"]
    assert owner["locator"] == machine["locator"]


def test_both_publish_through_the_same_request_builder():
    for evidence in (automated(), manual()):
        built = p.PublicationRequest(run_id="r", job="j", filing="f")
        built.register(registration())
        built.publish(built.observe(observation([evidence])))
        assert built.build()["observations"][0]["evidence"][0]["completeness"] == "reproducible"


def test_an_owner_note_never_makes_a_reading_reproducible():
    noted = manual(reopened_text=None, note="checked against the PDF by hand")
    assert noted.completeness == "partial" and noted.verification is None
    built = p.PublicationRequest(run_id="r", job="j", filing="f")
    built.register(registration())
    built.publish(built.observe(observation([noted])))
    with pytest.raises(p.PublicationBuildError, match="E-1"):
        built.build()
    # Code reopening the place and finding other text is no verification either.
    assert manual(reopened_text="10,250").completeness == "partial"
    with pytest.raises(OwnerEvidenceError, match="note is no location"):
        owner_evidence(None, document=registration(), printed_text="10,240", reader_version="v", config={}, note="trust me")


def test_an_unregistered_or_malformed_document_is_refused():
    with pytest.raises(OwnerEvidenceError, match="document_ref"):
        manual(document=registration(document="other.htm"))


def test_a_sentence_the_refresh_read_becomes_text_evidence_with_its_mapping():
    html = gzip.open(Path(__file__).parent / "fixtures" / "dell_q3fy27_8k_ex991.htm.gz", "rt").read()
    source = TextSource(phrase=["ai", "backlog", "after", "booking"], unit_words=["$", "billion"], provenance=PROVENANCE)
    got = read_text(parse_document(html, "https://www.sec.gov/x.htm"), source)
    locator = text_locator(got)
    evidence = owner_evidence(locator, document=registration(), printed_text=locator.value_text, reader_version="v",
                              config={}, reopened_text=locator.value_text, unit_text="$", scale_text="billion",
                              mapping_ref=text_mapping_ref("kpi_operating.ai_orders", source))
    payload = evidence.payload()
    assert evidence_problem(payload) is None and payload["kind"] == "text"
    assert payload["locator"]["value_text"] == "$60.2 billion" and payload["locator"]["unit_words"] == ["$", "billion"]
    assert payload["mapping_ref"].startswith("sources:v2:kpi_operating.ai_orders@")
    with pytest.raises(OwnerEvidenceError):
        text_locator(replace(got, found=replace(got.found, status="none", reason="gone")))
