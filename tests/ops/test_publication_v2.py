"""Publication requests, contract version 2 (kpi_extractor/ops/publication.py `PublicationRequest`), built from typed
evidence and source-document registrations. The evidence comes from the backend's shared fixtures
(tests/fixtures/evidence_v2/); the backend's own request fixtures will join them in tests/fixtures/evidence_v2/.
Every observation and event ID here is SYNTHETIC."""
import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from kpi_extractor.domain import derivation as d
from kpi_extractor.domain.registered_documents import document_ref_of, registration_problem
from kpi_extractor.evidence import (DerivationInput, DerivationLocator, Evidence, ModelRef, PageLocator, PageReader,
                                    TableLocator, TextLocator, Verification, XbrlLocator, evidence_problem)
from kpi_extractor.ops import publication as p

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "evidence_v2"
COMPANY = "co_fixture"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())["evidence"]


def _locator(kind: str, loc: dict):
    if kind == "xbrl":
        return XbrlLocator(**loc)
    if kind == "table":
        return TableLocator(**{**loc, "section": tuple(loc["section"]), "column_header": tuple(loc["column_header"])})
    if kind == "text":
        return TextLocator(**{**loc, "unit_words": tuple(loc["unit_words"])})
    if kind == "page":
        return PageLocator(**{**loc, "bbox": tuple(loc["bbox"]), "readers": tuple(PageReader(**r) for r in loc["readers"]),
                              "column_header": tuple(loc["column_header"])})
    return DerivationLocator(**{**loc, "inputs": tuple(DerivationInput(**i) for i in loc["inputs"])})


def typed(e: dict) -> Evidence:
    """A typed Evidence from a contract payload (the shared fixtures' shape)."""
    check = e.get("verification")
    return Evidence(
        locator=_locator(e["kind"], e["locator"]), printed_text=e.get("printed_text"), reader=e["reader"],
        reader_version=e["reader_version"], reader_config=e["reader_config"], source_published_at=e["source_published_at"],
        source_published_precision=e["source_published_precision"],
        source_published_confidence=e["source_published_confidence"], source_published_zone=e.get("source_published_zone"),
        completeness=e["completeness"], disclosure_role=e["disclosure_role"], document_ref=e.get("document_ref"),
        accession=e.get("accession"), document=e.get("document"), document_sha256=e.get("document_sha256"),
        archive_key=e.get("archive_key"), unit_text=e.get("unit_text"), scale_text=e.get("scale_text"),
        ingested_at=e.get("ingested_at"), ingested_precision=e.get("ingested_precision", "unknown"),
        models=tuple(ModelRef(**m) for m in e.get("models", [])), mapping_ref=e.get("mapping_ref"),
        verification=Verification(reopened_text=check["reopened_text"], reader_version=check["reader_version"]) if check else None)


def registration(**change) -> dict:
    """The fixtures' one document (fix-ex99.htm), registered for co_fixture."""
    e = fixture("valid_table")
    doc = {"document_ref": e["document_ref"], "company_id": COMPANY, "cik": "0000000000", "accession": e["accession"],
           "document": e["document"], "document_type": "EX-99.1", "form": "8-K",
           "url": "https://www.sec.gov/Archives/edgar/data/0/000000000026000002/fix-ex99.htm",
           "content_sha256": e["document_sha256"], "byte_length": 1024, "capture": "fixture",
           "disclosed_at": e["source_published_at"], "disclosed_precision": "second", "disclosed_basis": "edgar_acceptance"}
    doc.update(change)
    return doc


def observation(evidence, **change) -> p.Observation:
    base = p.Observation(COMPANY, "segments", "europe", "2026", "Q2", "2026-06-27", Decimal("10240000000"), "currency", "USD",
                         "def:co_fixture:segments:europe:1", "basis:co_fixture:segments:1", tuple(evidence),
                         {"group_label": "Segments", "kpi_label": "Europe"})
    return replace(base, **change)


def request(**kw) -> p.PublicationRequest:
    return p.PublicationRequest(run_id=kw.get("run_id", "run-fixture-1"), job="extract:FIX", filing="0000000000-26-000002")


# The value each shared fixture prints (contract v2 section 5: a record must print its observation's value).
PRINTS = {"table": (Decimal("10240000000"), "currency"), "text": (Decimal("1.65"), "percent"),
          "xbrl": (Decimal("21701000000"), "currency"), "page_pdf": (Decimal("37556300000"), "currency")}


def reprinted(e: dict, text: str) -> dict:
    """A synthetic table record printing `text` (cell, printed text and reopening kept together)."""
    return {**e, "printed_text": text, "locator": {**e["locator"], "cell_text": text},
            "verification": {**e["verification"], "reopened_text": text}}


def first_publication(kind: str = "table", **kw) -> dict:
    built = request(**kw)
    built.register(registration())
    value, unit = PRINTS[kind]
    currency = {"page_pdf": "TWD", "text": None}.get(kind, "USD")  # NT$ on the page (contract v2 section 8.3)
    ref = built.observe(observation([typed(fixture(f"valid_{kind}"))], value=value, unit=unit, currency=currency))
    built.publish(ref)
    return built.build()


def test_the_registration_is_the_fixtures_document():
    assert registration_problem(registration()) is None
    assert document_ref_of(COMPANY, "0000000000-26-000002", "fix-ex99.htm", fixture("valid_table")["document_sha256"]) \
        == fixture("valid_table")["document_ref"]


@pytest.mark.parametrize("kind", ["table", "text", "xbrl", "page_pdf"])
def test_a_first_publication_carries_the_typed_evidence_and_its_document(kind):
    built = first_publication(kind)
    assert built["contract_version"] == 2 and built["actor"] == {"kind": "extractor", "ref": "extractor"}
    assert built["source_documents"] == [registration()]
    (obs,) = built["observations"]
    assert obs["ref"] == "o1" and obs["value"] == str(PRINTS[kind][0]) and obs["validity"] == "valid"
    assert obs["evidence"] == [fixture(f"valid_{kind}")]
    assert all(evidence_problem(e) is None for e in obs["evidence"])
    assert built["events"] == [{"type": "PUBLISH", "observation": "o1", "predecessor_event_id": None,
                                "reason_code": "first_disclosure"}]
    assert p.publish_payload(built) == {"contract_version": 2, "request": built}


def test_operation_ids_are_deterministic_and_retry_safe():
    assert first_publication()["operation_id"] == first_publication()["operation_id"]
    assert first_publication()["operation_id"] == first_publication("text")["operation_id"]  # same slot, same operation
    assert first_publication()["operation_id"] != first_publication(run_id="run-fixture-2")["operation_id"]
    assert first_publication()["operation_id"].startswith("ext_")


@pytest.mark.parametrize("name", ["partial_incomplete_table"])
def test_partial_evidence_is_never_enough_to_publish(name):
    built = request()
    built.register(registration())
    built.publish(built.observe(observation([typed({**fixture("valid_table"), "completeness": "partial"})])))
    with pytest.raises(p.PublicationBuildError, match="E-1"):
        built.build()


@pytest.mark.parametrize("bad, why", [
    ({"verification": None}, "verification"),
    ({"reader_config": "md5:x"}, "reader_config"),
    ({"printed_text": "10240"}, "cell_text differs"),
])
def test_every_record_runs_through_the_contract_check(bad, why):
    payload = {**fixture("valid_table"), **bad}
    if payload["verification"] is None:
        payload.pop("verification")
    built = request()
    built.register(registration())
    built.publish(built.observe(observation([typed(payload)])))
    with pytest.raises(p.PublicationBuildError, match=why):
        built.build()


@pytest.mark.parametrize("document, why", [
    (None, "not registered"),
    (registration(company_id="co_other", document_ref=document_ref_of("co_other", "0000000000-26-000002", "fix-ex99.htm",
                                                                      fixture("valid_table")["document_sha256"])), "not registered"),
    (registration(disclosed_at="2026-07-31", disclosed_precision="date", disclosed_basis="filing_date"), "disclosure"),
])
def test_reproducible_evidence_cites_its_own_registered_document(document, why):
    built = request()
    if document is not None:
        built.register(document)
    built.publish(built.observe(observation([typed(fixture("valid_table"))])))
    with pytest.raises(p.PublicationBuildError, match=why):
        built.build()


def test_a_document_registered_earlier_is_checked_but_not_sent_again():
    built = request()
    built.register(registration(), already_registered=True)
    built.publish(built.observe(observation([typed(fixture("valid_table"))])))
    assert "source_documents" not in built.build()


def test_a_registration_that_fails_section_2_is_refused():
    with pytest.raises(p.PublicationBuildError, match="document_ref is not the hash"):
        request().register(registration(document="other.htm"))
    with pytest.raises(p.PublicationBuildError, match="archive_key"):
        request().register(registration(capture="archive"))


def test_an_earlier_equivalent_disclosure_is_evidence_alone_with_its_continuity():
    built = request()
    built.register(registration())
    continuity = {"basis": "mapping"}
    built.add_evidence("obs_synthetic_europe_q2", typed(fixture("valid_text")), continuity)
    out = built.build()
    assert "events" not in out and "observations" not in out
    assert out["evidence"] == [{"observation": "obs_synthetic_europe_q2", **fixture("valid_text"), "continuity": continuity}]


@pytest.mark.parametrize("continuity", [None, {}, {"basis": "same_value"}, {"basis": "relationship"},
                                        {"basis": "owner_decision"}])
def test_evidence_is_never_attached_without_a_continuity_basis_the_extractor_can_state(continuity):
    """Contract v2 section 8.2: equal value, unit and currency never make two printings one observation; the extractor
    states xbrl_fact, mapping or relationship (owner_decision is the owner's, never the extractor's)."""
    with pytest.raises(p.PublicationBuildError, match="continuity"):
        request().add_evidence("obs_synthetic_europe_q2", typed(fixture("valid_text")), continuity)


def test_the_actor_is_always_the_extractor():
    built = first_publication()
    with pytest.raises(p.PublicationBuildError, match="never as owner"):
        p.publish_payload({**built, "actor": {"kind": "owner", "ref": "x"}})
    for kind, reason in [("PUBLISH", "legacy_baseline"), ("PUBLISH", "owner_removed")]:
        with pytest.raises(p.PublicationBuildError, match="not the extractor's"):
            request().publish("o1", reason_code=reason)
    with pytest.raises(TypeError):
        p.PublicationRequest(run_id="r", job="j", filing="f", actor_kind="owner")  # type: ignore[call-arg]


def test_a_restatement_needs_continuity():
    with pytest.raises(p.PublicationBuildError, match="continuity"):
        request().restate("o1", replaces_observation_id="obs_x", predecessor_event_id="0b6f3a9e-1d2c-4e5f-8a7b-9c0d1e2f3a4b",
                          continuity={})


# --- derivation within one request (G-BAM) --------------------------------------------------------------------------

BASIS = "basis:co_fixture:geo:1"


def quarter(name: str, millions: int, observation_id: str, event_id: str, available: str) -> d.DerivationValue:
    return d.DerivationValue(Decimal(millions * 1_000_000), "currency", "USD", BASIS, "2025", name, observation_id, event_id,
                             available, "date", "source")


def year_reading(printed: str = "779") -> Evidence:
    return replace(typed(reprinted(fixture("valid_table"), printed)), source_published_at="2026-03-02",
                   source_published_precision="date")


def year_document() -> dict:
    return registration(disclosed_at="2026-03-02", disclosed_precision="date", disclosed_basis="filing_date")


def canada(period: str, value: Decimal, evidence) -> p.Observation:
    return observation(evidence, group_key="geo", kpi_key="canada", fiscal_year="2025", fiscal_period=period,
                       period_end="2025-12-31", value=value, definition_ref="def:co_fixture:geo:canada:1", basis_ref=BASIS,
                       attributes=None)


def test_a_derived_q4_names_the_year_published_in_the_same_request_by_its_event():
    built = request()
    built.register(year_document())
    year = built.observe(canada("FY", Decimal(779_000_000), [year_reading()]))
    served = built.publish(year)
    assert served == "#1"
    result = d.q4_from_fy_less_q1_q3(
        fy=quarter("FY", 779, year, served, "2026-03-02"),
        q1=quarter("Q1", 184, "obs_synthetic_q1", "0b6f3a9e-1d2c-4e5f-8a7b-9c0d1e2f3a4b", "2025-05-12"),
        q2=quarter("Q2", 196, "obs_synthetic_q2", "1c7a4b0f-2e3d-4f60-9b8c-0d1e2f3a4b5c", "2025-08-08"),
        q3=quarter("Q3", 204, "obs_synthetic_q3", "2d8b5c1a-3f4e-4071-ac9d-1e2f3a4b5c6d", "2025-11-07"))
    fourth = built.observe(canada("Q4", result.value, [d.derivation_evidence(result, reader_version="t", config={})]))
    assert built.publish(fourth) == "#2"
    out = built.build()
    derived = out["observations"][1]
    assert derived["value"] == "195000000" and derived["evidence"][0]["kind"] == "derivation"
    assert derived["evidence"][0]["locator"]["inputs"][0] == {
        "name": "FY", "observation_id": "o1", "event_id": "#1", "value": "779000000", "unit": "currency", "currency": "USD",
        "basis_ref": BASIS, "available_at": "2026-03-02"}
    assert derived["evidence"][0]["source_published_at"] == "2026-03-02"


def test_a_derivation_naming_an_event_the_request_does_not_hold_is_refused():
    built = request()
    result = d.q4_from_fy_less_q1_q3(
        fy=quarter("FY", 779, "obs_synthetic_fy", "#3", "2026-03-02"),
        q1=quarter("Q1", 184, "obs_synthetic_q1", "0b6f3a9e-1d2c-4e5f-8a7b-9c0d1e2f3a4b", "2025-05-12"),
        q2=quarter("Q2", 196, "obs_synthetic_q2", "1c7a4b0f-2e3d-4f60-9b8c-0d1e2f3a4b5c", "2025-08-08"),
        q3=quarter("Q3", 204, "obs_synthetic_q3", "2d8b5c1a-3f4e-4071-ac9d-1e2f3a4b5c6d", "2025-11-07"))
    built.publish(built.observe(canada("Q4", result.value, [d.derivation_evidence(result, reader_version="t", config={})])))
    with pytest.raises(p.PublicationBuildError, match="does not hold"):
        built.build()


def test_a_misread_input_corrects_the_derived_figure_in_the_same_batch_and_keeps_the_earlier_derivation():
    """G-BAM Phase 2: Q2 was misread (196M stored, the filing prints 197M). The request corrects Q2 and corrects the
    derived Q4 with `input_corrected`, naming Q2's correction by `#1`. The earlier derivation's evidence is unchanged."""
    q1 = quarter("Q1", 184, "obs_synthetic_q1", "0b6f3a9e-1d2c-4e5f-8a7b-9c0d1e2f3a4b", "2025-05-12")
    q3 = quarter("Q3", 204, "obs_synthetic_q3", "2d8b5c1a-3f4e-4071-ac9d-1e2f3a4b5c6d", "2025-11-07")
    fy = quarter("FY", 779, "obs_synthetic_fy", "3e9c6d2b-4a5f-4182-bdae-2f3a4b5c6d7e", "2026-03-02")
    old = d.q4_from_fy_less_q1_q3(fy=fy, q1=q1, q2=quarter("Q2", 196, "obs_synthetic_q2", "1c7a4b0f-2e3d-4f60-9b8c-0d1e2f3a4b5c",
                                                           "2025-08-08"), q3=q3)
    old_payload = d.derivation_evidence(old, reader_version="t", config={}).payload()

    built = request()
    built.register(year_document())
    q2 = built.observe(canada("Q2", Decimal(197_000_000), [year_reading("197")]))
    fixed = built.correct(q2, replaces_observation_id="obs_synthetic_q2", reason_code="misread_value", proof=(f"{q2}#0",),
                          predecessor_event_id="1c7a4b0f-2e3d-4f60-9b8c-0d1e2f3a4b5c")
    new = d.q4_from_fy_less_q1_q3(fy=fy, q1=q1, q2=quarter("Q2", 197, q2, fixed, "2026-03-02"), q3=q3)
    fourth = built.observe(canada("Q4", new.value, [d.derivation_evidence(new, reader_version="t", config={})]))
    built.correct(fourth, replaces_observation_id="obs_synthetic_q4", reason_code="input_corrected", proof=(f"{q2}#0",),
                  predecessor_event_id="4fad7e3c-5b60-4293-8ebf-3a4b5c6d7e8f", related_event_ids=(fixed,))
    out = built.build()
    assert [e["type"] for e in out["events"]] == ["CORRECT", "CORRECT"]
    assert out["events"][1]["reason_code"] == "input_corrected" and out["events"][1]["related_event_ids"] == ["#1"]
    assert out["validity"] == [{"observation": "obs_synthetic_q2", "state": "invalid", "reason_code": "misread_value",
                                "evidence_ids": ["o1#0"]},
                               {"observation": "obs_synthetic_q4", "state": "invalid", "reason_code": "input_corrected",
                                "evidence_ids": ["o1#0"]}]
    assert out["observations"][1]["value"] == "194000000"
    assert old_payload == d.derivation_evidence(old, reader_version="t", config={}).payload()  # the earlier one stands
    assert old_payload["locator"]["inputs"][2]["value"] == "196000000"


def test_a_derived_figure_cannot_come_before_its_inputs_event():
    built = request()
    built.register(year_document())
    result = d.q4_from_fy_less_q1_q3(
        fy=quarter("FY", 779, "o2", "#2", "2026-03-02"),
        q1=quarter("Q1", 184, "obs_synthetic_q1", "0b6f3a9e-1d2c-4e5f-8a7b-9c0d1e2f3a4b", "2025-05-12"),
        q2=quarter("Q2", 196, "obs_synthetic_q2", "1c7a4b0f-2e3d-4f60-9b8c-0d1e2f3a4b5c", "2025-08-08"),
        q3=quarter("Q3", 204, "obs_synthetic_q3", "2d8b5c1a-3f4e-4071-ac9d-1e2f3a4b5c6d", "2025-11-07"))
    built.publish(built.observe(canada("Q4", result.value, [d.derivation_evidence(result, reader_version="t", config={})])))
    built.publish(built.observe(canada("FY", Decimal(779_000_000), [year_reading()])))
    with pytest.raises(p.PublicationBuildError, match="does not come before"):
        built.build()


def test_correct_needs_proof_and_input_corrected_names_its_input():
    with pytest.raises(p.PublicationBuildError, match="proof"):
        request().correct("o1", replaces_observation_id="x", predecessor_event_id="y", reason_code="misread_value", proof=())
    with pytest.raises(p.PublicationBuildError, match="names the event"):
        request().correct("o1", replaces_observation_id="x", predecessor_event_id="y", reason_code="input_corrected",
                          proof=("o1#0",))


def test_the_v1_builder_still_builds_its_fixtures_request_shape():
    v1 = json.loads((FIXTURES.parent / "l5_publish_v1" / "withdrawal.json").read_text())["request"]
    assert p.publish_payload(v1)["contract_version"] == 1


def test_a_bare_dollar_in_a_release_resolves_through_the_issuers_single_reporting_currency():
    """Contract 8.3 as the backend applies it: a release with no recorded currency, an issuer whose other filings all
    report USD -> the bare `$` is USD; with two issuer currencies it stays unresolved and the record is refused."""
    from kpi_extractor.evidence.printed import DEFER
    built = p.PublicationRequest(run_id="r", job="j", filing="a", filing_currencies={"rel": None, "q1": "USD", "q2": "USD"})
    assert built._reporting_currency("rel") == "USD" and built._reporting_currency("unknown") is DEFER
    mixed = p.PublicationRequest(run_id="r", job="j", filing="a", filing_currencies={"rel": None, "q1": "USD", "q2": "CAD"})
    assert mixed._reporting_currency("rel") is None
