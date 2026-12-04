"""The contract-v1 publication request builder (kpi_extractor/ops/publication.py), against the backend's shared fixtures.

tests/fixtures/l5_publish_v1/ is a copy of quotiva-co/quotiva supabase/tests/contracts/l5-publish-v1/ (contracts X-5): the
backend drives each request through its database; here the builder must produce the same request from the extractor's
own value shape, so both sides test the same examples. Refresh the copy when the backend's fixtures change."""
import json
from pathlib import Path

import pytest

from kpi_extractor.ops import publication as p

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "l5_publish_v1"
NAMES = sorted(path.stem for path in FIXTURES.glob("*.json"))
# What a native evidence record needs per kind (contracts 4.2), as the backend's database checks it.
NEEDS = {"xbrl": ("concept", "dimensions", "period"), "table": ("table", "row_label", "row_index", "column_header", "column_index"),
         "text": ("block_id", "quote", "value_text")}


def load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def build(fixture: dict) -> dict:
    inputs = dict(fixture["extractor_input"])
    builder = getattr(p, inputs.pop("builder"))
    if "source" in inputs:
        inputs["source"] = p.EvidenceSource(**inputs["source"])
    value = inputs.pop("value", None)
    return builder(value, **inputs) if builder is p.build_publish_request else builder(value=value, **inputs)


def test_the_fixtures_are_present():
    assert NAMES == ["first_publication_table", "first_publication_text", "first_publication_xbrl",
                     "invalid_missing_reproducible_evidence", "withdrawal"]


@pytest.mark.parametrize("name", [n for n in NAMES if "builder_error" not in load(n)])
def test_the_builder_produces_the_fixtures_request(name):
    fixture = load(name)
    assert build(fixture) == fixture["request"]


@pytest.mark.parametrize("name", [n for n in NAMES if load(n)["request"].get("observations") and "builder_error" not in load(n)])
def test_built_evidence_has_every_field_its_kind_needs(name):
    for observation in build(load(name))["observations"]:
        for evidence in observation["evidence"]:
            assert all(evidence["locator"].get(field) not in (None, "") for field in NEEDS[evidence["kind"]])
            assert evidence["completeness"] == "reproducible"


def test_a_legacy_locator_lacking_required_fields_is_refused_not_filled_in():
    fixture = load("invalid_missing_reproducible_evidence")
    with pytest.raises(p.PublicationBuildError) as refused:
        build(fixture)
    assert set(refused.value.missing) == set(fixture["builder_error"]["missing"])


@pytest.mark.parametrize("locator, why", [
    ({"kpi": "g.k"}, "legacy locator"),
    ({"concept": "us-gaap:Revenues", "tagged": True}, "legacy locator"),  # no dimensions named
    ({"concept": "us-gaap:Revenues", "dimensions": {}}, "no start"),  # a duration fact without its start
    ({"block": "A_P1", "quote": "", "value_text": "1"}, "legacy locator"),
])
def test_other_legacy_locators_are_refused(locator, why):
    value = {**load("first_publication_xbrl")["extractor_input"]["value"], "locator": locator}
    with pytest.raises(p.PublicationBuildError, match=why):
        p.evidence_from_value(value, p.EvidenceSource(accession="0000000000-26-000001"))


def test_an_instant_fact_needs_no_start():
    value = {**load("first_publication_xbrl")["extractor_input"]["value"],
             "locator": {"concept": "us-gaap:Revenues", "dimensions": {}, "instant": True}}
    evidence = p.evidence_from_value(value, p.EvidenceSource(accession="0000000000-26-000001"))
    assert evidence["locator"]["period"] == {"instant": "2026-06-27"}


@pytest.mark.parametrize("change, why", [({"method": "derived"}, "derived"), ({"method": "chart"}, "chart"),
                                         ({"validation_status": "needs_review"}, "needs_review")])
def test_values_that_cannot_publish_natively_are_refused(change, why):
    inputs = load("first_publication_xbrl")["extractor_input"]
    value = {**inputs["value"], **change}
    with pytest.raises(p.PublicationBuildError, match=why):
        p.build_publish_request(value, **{**{k: v for k, v in inputs.items() if k not in ("builder", "value", "source")},
                                          "source": p.EvidenceSource(**inputs["source"])})


def test_a_table_cell_needs_its_printed_text():
    inputs = load("first_publication_table")["extractor_input"]
    with pytest.raises(p.PublicationBuildError, match="printed text"):
        p.evidence_from_value(inputs["value"], p.EvidenceSource(**inputs["source"]))


def test_the_operation_id_is_stable_for_a_retry_and_differs_otherwise():
    inputs = load("first_publication_xbrl")["extractor_input"]
    first, again = build(load("first_publication_xbrl")), build(load("first_publication_xbrl"))
    assert first["operation_id"] == again["operation_id"]
    slot = p.slot_of("co_fixture", inputs["value"], inputs["basis_ref"])
    base = p.operation_id("run-1", "job", "acc-1", slot)
    assert base == p.operation_id("run-1", "job", "acc-1", slot)
    assert len({base, p.operation_id("run-2", "job", "acc-1", slot), p.operation_id("run-1", "other", "acc-1", slot),
                p.operation_id("run-1", "job", "acc-2", slot), p.operation_id("run-1", "job", "acc-1", slot + "x")}) == 5


def test_the_control_payload_names_the_contract_version():
    request = load("first_publication_xbrl")["request"]
    assert p.publish_payload(request) == {"contract_version": 1, "request": request}
