"""Resolutions as registry request sections, and the real-source registry fixtures written for the backend's integrated
tests (tests/fixtures/identity/registry_requests). Document bytes come from the public-source cache; without it the
byte checks are skipped and the structural ones still run."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from kpi_extractor.identity.decisions import entity_review, request_sections
from kpi_extractor.identity.passages import Passage, SourceText, reopen
from kpi_extractor.identity.resolver import DECIDED, UNRESOLVED, Resolution
from kpi_extractor.registry.view import RegistryView
from tests.identity.conftest import benchmark_sources, cached

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "identity" / "registry_requests"
TEXT = {"block_id": "P1", "block_index": 1, "block_sha256": "a" * 64}


def test_a_decided_change_cites_its_reopened_quotations_by_token():
    resolution = Resolution(DECIDED, "REDEFINED", decided_by="resolver:p3-1", rationale="moved",
                            quotes=[("relationship", Passage("new", "text", TEXT, "We moved X.", True)),
                                    ("old_definition", Passage("old", "text", TEXT, "X includes a.", True)),
                                    ("new_definition", Passage("new", "text", TEXT, "X includes a and b.", True))])
    sections = request_sections(resolution, "co_fixture", [("seg", "x")], [("seg", "x")], [{"document_ref": "doc_new"}],
                                {"new": "doc_new", "old": "doc_old"}, effective_from={"fiscal_year": "2026", "fiscal_period": "Q1"})
    (relationship,) = sections["relationships"]
    assert relationship["type"] == "REDEFINED" and relationship["evidence_ids"] == ["&q1", "&q2", "&q3"]
    assert [q["purpose"] for q in sections["decision_evidence"]] == ["relationship", "old_definition", "new_definition"]
    assert all(q["completeness"] == "reproducible" and q["verification"]["reopened"] for q in sections["decision_evidence"])
    assert "candidates" not in sections


def test_an_unresolved_identity_keeps_the_reading_provisional_with_its_candidate():
    resolution = Resolution(UNRESOLVED, missing=["no issuer statement"], proposed=None)
    sections = request_sections(resolution, "co_fixture", [("seg", "x")], [("seg", "y")], [], {}, metric_key="y_revenue")
    assert sections["relationships"][0]["type"] == "UNCERTAIN" and sections["relationships"][0]["evidence_ids"] == []
    (candidate,) = sections["candidates"]
    assert candidate["kind"] == "identity" and candidate["signature"]["predecessors"] == [{"group_key": "seg", "kpi_key": "x"}]
    assert [link["status"] for link in sections["series_links"]] == ["provisional"]


def test_a_quotation_read_but_not_reopened_stays_partial_and_cannot_decide():
    resolution = Resolution(DECIDED, "RENAMED", decided_by="resolver:p3-1",
                            quotes=[("relationship", Passage("new", "text", TEXT, "Renamed X to Y.", False))])
    assert not resolution.complete
    sections = request_sections(resolution, "co_fixture", [("s", "x")], [("s", "y")], [], {"new": "doc_new"})
    assert sections["decision_evidence"][0]["completeness"] == "partial"


def test_an_entity_change_puts_every_measure_of_the_entity_under_review():
    view = RegistryView("co_fixture", metrics=[{"metric_id": "rev", "entity_id": "e1"}, {"metric_id": "ebita", "entity_id": "e1"},
                                                {"metric_id": "other", "entity_id": "e9"}],
                        links=[{"group_key": "rev", "kpi_key": "a", "metric_id": "rev", "status": "established"},
                               {"group_key": "ebita", "kpi_key": "a", "metric_id": "ebita", "status": "established"},
                               {"group_key": "rev", "kpi_key": "z", "metric_id": "other", "status": "established"}])
    review = entity_review(view, "co_fixture", {"relationship_id": "r1", "type": "MERGED", "from_entities": ["e1", "e2"],
                                                "to_entities": ["e3"]})
    assert sorted((c["signature"]["group_key"], c["signature"]["kpi_key"]) for c in review) == [("ebita", "a"), ("rev", "a")]
    assert entity_review(view, "co_fixture", {"type": "SAME"}) == []


def fixtures() -> list[Path]:
    return sorted(FIXTURES.glob("*.json"))


def test_the_three_registry_fixtures_are_written():
    assert [p.stem for p in fixtures()] == ["redefined_jci_emea_la", "renamed_app_advertising", "unsafe_adbe_digital_media"]


@pytest.mark.parametrize("path", fixtures(), ids=lambda p: p.stem)
def test_each_fixture_meets_the_backends_rules(path):
    fixture = json.loads(path.read_text())
    request = fixture["request"]
    quotes = {q["ref"]: q for q in request["decision_evidence"]}
    documents = {d["document_ref"] for d in request["source_documents"]}
    assert all(q["document_ref"] in documents for q in quotes.values())
    for relationship in request["relationships"]:
        purposes = {quotes[t[1:]]["purpose"] for t in relationship["evidence_ids"]
                    if quotes[t[1:]]["completeness"] == "reproducible"}
        if relationship["type"] in ("SAME", "RENAMED"):
            assert purposes & {"relationship", "continuity"}
        elif relationship["type"] != "UNCERTAIN":
            assert {"relationship", "old_definition", "new_definition"} <= purposes
        assert relationship["decided_by"] == "resolver:p3-1"
    if fixture["expect"]["type"] == "UNCERTAIN":
        assert [l["status"] for l in request["series_links"]] == ["provisional"]
        assert request["candidates"][0]["kind"] == "identity"


@pytest.mark.parametrize("path", fixtures(), ids=lambda p: p.stem)
def test_each_fixture_quotation_is_verbatim_at_its_place_in_the_cached_bytes(path):
    fixture = json.loads(path.read_text())
    request = fixture["request"]
    by_url = {s["url"]: key for key, s in benchmark_sources().items()}
    sources: dict[str, SourceText] = {}
    for document in request["source_documents"]:
        source = cached(by_url[document["url"]])
        assert hashlib.sha256(source.raw).hexdigest() == document["content_sha256"]
        sources[document["document_ref"]] = source
    for quote in request["decision_evidence"]:
        assert reopen(sources[quote["document_ref"]], quote["locator"], quote["quote"], quote["kind"]), quote["ref"]
