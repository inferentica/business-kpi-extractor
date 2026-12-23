"""FDT-S2 Protocol 4 adversarial CI suite: classification authority, identity stability, open discovery,
pre-classification candidate durability, evidence-format neutrality, and CRI-01 Part 1 fail-closed defaults."""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from kpi_extractor.discovery.establish import (Establisher, content_id, establish_candidates, printing_quote,
                                               view_after)
from kpi_extractor.discovery.model import (Discovery, Known, Reading, entity_key_of, metric_key_of,
                                           source_entity_key_of, source_metric_key_of)
from kpi_extractor.discovery.sentences import metric_sentences
from kpi_extractor.discovery.tables import TableDiscovery, blocks, column_periods
from kpi_extractor.discovery.xbrl import BOOKKEEPING_AXES, XbrlDiscovery, measure_of
from kpi_extractor.documents.document import parse_document
from kpi_extractor.domain.periods import FinancialPeriod
from kpi_extractor.domain.units import UnitDescriptor, unit_descriptor_problem
from kpi_extractor.evidence import Evidence, PageLocator, PageReader, Verification, XbrlLocator, sha256_hex
from kpi_extractor.identity.contracts import (FDT_V1_MEASURE_FAMILIES, SubjectContext,
                                              measure_family_compatible, measures_economically_compatible)
from kpi_extractor.identity.statements import defines, is_off_topic
from kpi_extractor.ops.publication import PublicationBuildError, PublicationRequest
from kpi_extractor.owner.resolve import Fact
from kpi_extractor.registry.requests import (Quote, classification_assertion, entity, entity_annotation, entity_kind,
                                             measure_type, taxonomy_version, taxonomy_version_state)
from kpi_extractor.registry.view import RegistryView
from kpi_extractor.sources.documents import SourceDocument
from kpi_extractor.steps.registry_identity import build_runtime_identity_inputs

URL = "https://example.test/s2-filing.htm"
ACC = "0000999999-26-000001"
DOC_TIME = "2026-11-05T16:00:00Z"


def _fiscal(end: date, months: int) -> tuple[str, str]:
    if months == 12:
        return str(end.year), "FY"
    if months == 6:
        return str(end.year), "H1"
    if months == 9:
        return str(end.year), "9M"
    return str(end.year), f"Q{(end.month - 1) // 3 + 1}"


def _doc(raw: bytes = b"<html><body><p>Sample</p></body></html>") -> SourceDocument:
    return SourceDocument.from_bytes(
        raw, company_id="co_s2", cik="999999", document="s2-filing.htm", document_type="10-Q",
        url=URL, capture="fixture", accession=ACC, disclosed_at=DOC_TIME,
        disclosed_precision="second", disclosed_basis="edgar_acceptance",
    )


def _xbrl_ev(doc: SourceDocument, concept: str = "us-gaap:Revenues", dims: dict | None = None,
             printed: str = "42", start: str | None = "2026-07-01", end: str = "2026-09-30",
             scale: int | None = None, completeness: str = "reproducible",
             unit_text: str | None = None, unit_ref: str = "usd", unit: str = "iso4217:USD") -> Evidence:
    period = {"instant": end} if start is None else {"start": start, "end": end}
    loc = XbrlLocator(
        concept=concept,
        dimensions=dims or {},
        period=period,
        context_ref="c1",
        unit_ref=unit_ref,
        unit=unit,
        decimals="0",
        ix={"scale": str(scale)} if scale is not None else None,
    )
    return Evidence(
        locator=loc,
        printed_text=printed,
        reader="xbrl",
        reader_version="test-v2",
        reader_config=f"sha256:{sha256_hex('xbrl-test')}",
        source_published_at=doc.disclosed_at,
        source_published_precision="second",
        source_published_confidence="source",
        completeness=completeness,
        document_ref=doc.document_ref,
        accession=doc.accession,
        document=doc.document,
        document_sha256=doc.content_sha256,
        unit_text=unit_text,
        verification=Verification(printed, "test-v2") if completeness == "reproducible" else None,
    )


# --- 1. Identity stability: zero hash churn on reclassification -------------------------------------------------------

def test_source_anchored_keys_zero_hash_churn_on_reclassification():
    doc = _doc()
    ev = _xbrl_ev(doc, "ex:ComputeHours", {"ex:DataCenterAxis": "UsEast1Member"}, "1200", unit_ref="petabytes")
    base = Discovery(
        "new_member", "co_s2",
        {"source": "xbrl", "concept": "ex:ComputeHours", "members": {"DataCenterAxis": "UsEast1Member"}},
        "US East 1", "axis:DataCenterAxis:ComputeHours", None, None, doc.document_ref,
        [Reading("2026", "Q3", "2026-09-30", 1200, (ev,), (doc.payload(),), "current", doc.disclosed_at,
                 unit="petabytes_processed")],
        unit="petabytes_processed", classification_status="unclassified", unclassified_reason="novel_metric",
    )
    ek0 = source_entity_key_of(base)
    mk0 = source_metric_key_of(base, ("dc", "us_east_1"))
    assert ek0.startswith("entk:us_east_1~") and len(ek0.split("~")[1]) == 8
    assert mk0.startswith(f"metk:{ek0.split('~')[1]}.us_east_1~") and len(mk0.split("~")[1]) == 8

    # Reclassify entity_kind & measure repeatedly — keys must NOT churn.
    for new_kind, new_measure in (("segment", "revenue"), ("data_center", "operating_statistic"),
                                  ("vessel", "business_volume"), ("business", "profitability")):
        reclassified = replace(base, entity_kind=new_kind, measure=new_measure)
        assert source_entity_key_of(reclassified) == ek0
        assert source_metric_key_of(reclassified, ("dc", "us_east_1")) == mk0
        assert entity_key_of(reclassified, source_anchored=True) == ek0
        assert metric_key_of(reclassified, ("dc", "us_east_1"), source_anchored=True) == mk0

    # Changing the economic source context (different member) MUST mint a different key.
    other = replace(base, signature={**base.signature, "members": {"DataCenterAxis": "EuWest1Member"}})
    assert source_entity_key_of(other) != ek0
    assert source_metric_key_of(other) != mk0


def test_establisher_resolves_live_series_without_metric_key_hash_gate():
    doc = _doc()
    ev = _xbrl_ev(doc, "us-gaap:Revenues", {"StatementBusinessSegmentsAxis": "CloudMember"}, "500")
    disc = Discovery(
        "new_member", "co_s2",
        {"source": "xbrl", "concept": "us-gaap:Revenues", "members": {"StatementBusinessSegmentsAxis": "CloudMember"}},
        "Cloud", "segments", "revenue", "segment", doc.document_ref,
        [Reading("2026", "Q3", "2026-09-30", 500, (ev,), (doc.payload(),), "current", doc.disclosed_at,
                 unit="currency", currency="USD")],
        unit="currency",
    )
    # Seed a registry view with an arbitrary legacy metric_id (does NOT match metric_key_of hash!).
    view = RegistryView(
        "co_s2",
        links=[{"group_key": "segments", "kpi_key": "cloud", "metric_id": "met_legacy_fixed_id",
                "status": "established", "definition_ref": "def:co_s2:segments:cloud:1",
                "basis_ref": "basis:co_s2:segments:original"}],
        definitions=[{"definition_ref": "def:co_s2:segments:cloud:1", "metric_id": "met_legacy_fixed_id",
                      "terms": {"source": "xbrl", "measure": "revenue", "unit": "currency", "entity": "Cloud",
                                "concept": "us-gaap:Revenues",
                                "members": {"StatementBusinessSegmentsAxis": "CloudMember"}}}],
        bases=[{"basis_ref": "basis:co_s2:segments:original", "terms": {"structure": "original"}}],
    )
    plan = Establisher("co_s2", view, Known(), source_anchored_keys=True).plan([disc])[0]
    assert plan.state == "historical" and plan.metric_id == "met_legacy_fixed_id"


def test_sentence_candidate_id_excludes_mutable_measure():
    raw = (b"<html><body><p>During the quarter ended September 30, 2026, "
           b"Widget backlog reached $4.2 billion.</p></body></html>")
    parsed = parse_document(raw, URL)
    doc = _doc(raw)
    found = metric_sentences(parsed, "co_s2", _fiscal, source=doc, raw=raw, documents=(doc.payload(),))
    assert len(found) == 1
    assert "measure" not in found[0].signature
    assert found[0].candidate_id == replace(found[0], measure="business_volume").candidate_id


# --- 2. Unseen unit `petabytes_processed` & unseen entity scopes ------------------------------------------------------

def test_unseen_unit_petabytes_processed_validates_and_propagates():
    desc = UnitDescriptor(
        unit_status="issuer_specific", category="issuer_specific", unit_code="petabytes_processed",
        original_source_representation="petabytes processed",
    ).to_dict()
    assert unit_descriptor_problem(desc, "petabytes_processed", None) is None
    assert unit_descriptor_problem(desc, "petabytes_processed", "USD") is not None

    doc = _doc()
    ev = _xbrl_ev(doc, "ex:PetabytesProcessed", {"ex:RegionAxis": "ex:NaMember"}, "128",
                  unit_text="petabytes processed", unit_ref="petabytes", unit="ex:petabytes_processed")
    fp = FinancialPeriod(
        company_id="co_s2", fiscal_year_label="2026", fiscal_period_code="Q3",
        period_classification="standard_quarter", reporting_cadence="quarter",
        period_start_date=date(2026, 7, 1), period_end_date=date(2026, 9, 30),
    )
    disc = Discovery(
        "new_member", "co_s2",
        {"source": "xbrl", "concept": "ex:PetabytesProcessed", "members": {"RegionAxis": "NaMember"}},
        "North America", "axis:RegionAxis:PetabytesProcessed", None, "data_center", doc.document_ref,
        [Reading("2026", "Q3", "2026-09-30", 128, (ev,), (doc.payload(),), "current", doc.disclosed_at,
                 unit="petabytes_processed", unit_descriptor=desc, currency=None,
                 financial_period_id=fp.period_id, period_classification="standard_quarter")],
        unit="petabytes_processed", unit_descriptor=desc,
        classification_status="unclassified", unclassified_reason="novel_issuer_metric",
        entity_scope_code="data_center",
    )
    q = printing_quote(disc, "co_s2")
    assert q is not None and q.kind == "xbrl" and q.reopened
    page_ev = Evidence(
        locator=PageLocator(
            space="pdf_points", page_size={"width": 612, "height": 792}, origin="top_left",
            bbox=(10.0, 20.0, 100.0, 40.0), label={"series": "North America", "category": "Data"},
            value_source="text_layer", readers=(PageReader("pdf", "1.0", "text"),), page=3,
        ),
        printed_text="128", reader="pdf", reader_version="1.0", reader_config=f"sha256:{sha256_hex('pdf-test')}",
        source_published_at=doc.disclosed_at, source_published_precision="second",
        source_published_confidence="source", completeness="reproducible",
        document_ref=doc.document_ref, accession=doc.accession, document=doc.document,
        document_sha256=doc.content_sha256, verification=Verification("128", "1.0"),
    )
    pq = printing_quote(replace(disc, readings=[replace(disc.readings[0], evidence=(page_ev,))]), "co_s2")
    assert pq is not None and pq.kind == "page" and pq.reopened
    est = Establisher("co_s2", RegistryView("co_s2"), Known(), source_anchored_keys=True).establish(
        [disc], run_id="r_s2", job="discover", filing=ACC, documents=[doc.payload()],
        definition_quotes={disc.candidate_id: q},
    )
    assert est.request is not None, est.problems
    assert est.request["entities"][0]["kind"] == "unclassified"
    assert est.request["metrics"][0]["measure_type"] == "unclassified"
    assert est.request["observations"][0]["unit"] == "petabytes_processed"
    assert est.request["observations"][0]["currency"] is None
    assert est.mappings[0]["unit"] == "petabytes_processed"


@pytest.mark.parametrize("scope", ["vessel", "data_center", "satellite_constellation"])
def test_unseen_entity_scopes_accepted_without_crash(scope: str):
    assert entity_kind(scope) == "unclassified"
    e = entity("co_s2", f"entk:{scope}~12345678", scope, ["&q1"], description=scope)
    assert e["kind"] == "unclassified"
    ann = entity_annotation("co_s2", f"entk:{scope}~12345678", scope, "resolver:s2",
                            known_from=DOC_TIME, known_from_precision="second", is_entity_key=True)
    assert ann["entity_scope_code"] == scope
    assert measure_type("petabytes_processed") == "unclassified"


def test_invalid_entity_and_measure_slugs_still_rejected():
    with pytest.raises(ValueError):
        entity_kind("Bad Scope!!")
    with pytest.raises(ValueError):
        measure_type("123invalid")


# --- 3. Phase A candidate durability on forced Phase B failure --------------------------------------------------------

def test_phase_a_candidates_survive_forced_phase_b_failure():
    doc = _doc()
    bad_ev = _xbrl_ev(doc, "ex:UnknownMetric", {}, "999", completeness="partial")
    d1 = Discovery("new_member", "co_s2", {"source": "xbrl", "concept": "ex:UnknownMetric", "members": {}},
                   "Unknown Metric", "axis:x:UnknownMetric", None, None, doc.document_ref,
                   [Reading("2026", "Q3", "2026-09-30", 999, (bad_ev,), (doc.payload(),), "current")],
                   unclassified_reason="unknown_unit")
    d2 = Discovery("new_table_metric", "co_s2", {"source": "table", "group": "g", "section": "s", "row": "r", "total": "t"},
                   "Vessels Active", "table:g", None, "vessel", doc.document_ref, status="held",
                   reasons=["forced classifier outage"])
    q = Quote(ref="q_cand_1", company_id="co_s2", purpose="entity_kind", document_ref=doc.document_ref,
              quote="Vessels Active: 42", kind="xbrl", locator={"concept": "ex:Vessels", "context_ref": "c1"}, reopened=True)
    # Default build() still refuses empty observations/events.
    empty_req = PublicationRequest(run_id="r1", job="j1", filing=ACC)
    with pytest.raises(PublicationBuildError):
        empty_req.build()
    # Phase A candidate-only request retains 100% of candidates even when Phase B fails.
    phase_a = establish_candidates("co_s2", [d1, d2], run_id="r1", job="phase_a", filing=ACC,
                                   documents=[doc.payload()], quotes=[q])
    assert phase_a["contract_version"] == 2
    assert len(phase_a["candidates"]) == 2
    assert len(phase_a["candidate_states"]) == 2
    assert "observations" not in phase_a and "events" not in phase_a
    assert len(phase_a["decision_evidence"]) == 1
    # Phase B refuses partial evidence / unclassifiable metric — Phase A remains untouched.
    est_b = Establisher("co_s2", RegistryView("co_s2"), Known(), source_anchored_keys=True).establish(
        [d1, d2], run_id="r1", job="phase_b", filing=ACC, documents=[doc.payload()], definition_quotes={},
    )
    assert est_b.request is None or not est_b.request.get("observations")
    assert len(phase_a["candidates"]) == 2


# --- 4. Malformed evidence under unclassified refused -----------------------------------------------------------------

def test_malformed_or_partial_evidence_under_unclassified_is_refused():
    doc = _doc()
    partial_ev = _xbrl_ev(doc, "ex:CustomStock", {"ex:AssetClassAxis": "CreditMember"}, "700", completeness="partial")
    disc = Discovery(
        "new_member", "co_s2",
        {"source": "xbrl", "concept": "ex:CustomStock", "members": {"AssetClassAxis": "CreditMember"}},
        "Credit", "axis:AssetClassAxis:CustomStock", None, None, doc.document_ref,
        [Reading("2026", "Q3", "2026-09-30", 700, (partial_ev,), (doc.payload(),), "current")],
        classification_status="unclassified", unclassified_reason="unmapped_concept",
    )
    assert printing_quote(disc, "co_s2") is None
    plan = Establisher("co_s2", RegistryView("co_s2"), Known(), source_anchored_keys=True).plan([disc])[0]
    assert plan.state == "held" and "reproducible" in plan.reason


# --- 5. Decoupled identity & cross-measure merge refusal --------------------------------------------------------------

def test_all_9_fdt_families_and_ebitda_vs_oi_refused():
    assert len(FDT_V1_MEASURE_FAMILIES) == 9
    for fam in FDT_V1_MEASURE_FAMILIES:
        ctx = SubjectContext(subject_kind="metric", measure_family=fam, canonical_metric=f"{fam}_item",
                             unit="USD", definition_ref="def:1", basis_ref="basis:1")
        assert ctx.valid_measure
    ebitda = SubjectContext(subject_kind="metric", measure_family="profitability", canonical_metric="adjusted_ebitda",
                            unit="USD", definition_ref="def:ebitda", basis_ref="basis:1")
    oi = SubjectContext(subject_kind="metric", measure_family="profitability", canonical_metric="operating_income",
                        unit="USD", definition_ref="def:oi", basis_ref="basis:1")
    assert measure_family_compatible(ebitda, oi) is True
    assert measures_economically_compatible(ebitda, oi) is False

    u1 = SubjectContext(subject_kind="metric", measure_family="unclassified", canonical_metric="rpo",
                        unit="USD", definition_ref="def:rpo", basis_ref="basis:1")
    u2 = SubjectContext(subject_kind="metric", measure_family="unclassified", canonical_metric="rpo",
                        unit="USD", definition_ref="def:rpo", basis_ref="basis:1")
    u3 = SubjectContext(subject_kind="metric", measure_family="unclassified", canonical_metric="arr",
                        unit="USD", definition_ref="def:arr", basis_ref="basis:1")
    assert measures_economically_compatible(u1, u2) is True
    assert measures_economically_compatible(u1, u3) is False


def test_off_topic_filter_is_measure_aware():
    goodwill_text = "Goodwill balances for the North America segment include acquired intangible assets."
    assert is_off_topic(goodwill_text, "revenue") is True
    assert is_off_topic(goodwill_text, "financial_position") is False
    sbc_text = "Share-based compensation expense includes restricted stock units awarded to engineers."
    assert is_off_topic(sbc_text, "revenue") is True
    assert is_off_topic(sbc_text, "cost_expense") is False


# --- 6. Open XBRL discovery: instant facts, custom axes, bookkeeping exclusions, single member -----------------------

def test_open_xbrl_discovers_instants_custom_axes_and_logs_bookkeeping_exclusions():
    assert measure_of("Assets") is None
    assert measure_of("CapitalExpenditures") is None
    assert measure_of("RemainingPerformanceObligation") is None
    end = date(2026, 9, 30)
    facts = [
        # Instant stock fact on custom issuer axis
        Fact("AssetsUnderManagement", None, end, frozenset({("AssetClassAxis", "CreditMember")}), 5000.0, unit="usd"),
        Fact("AssetsUnderManagement", None, end, frozenset({("AssetClassAxis", "EquityMember")}), 3000.0, unit="usd"),
        # Single-member disclosure (kept in open mode with reason=single_member)
        Fact("RemainingPerformanceObligation", None, end, frozenset({("ContractDurationAxis", "LongTermMember")}), 800.0, unit="usd"),
        # Bookkeeping axis (excluded & logged)
        Fact("Assets", None, end, frozenset({("FairValueByFairValueHierarchyLevelAxis", "Level3Member")}), 120.0, unit="usd"),
        # Consolidation item (retained as held elimination candidate)
        Fact("Revenues", date(2026, 7, 1), end, frozenset({("ConsolidationItemsAxis", "IntersegmentEliminationMember")}), -50.0, unit="usd"),
        # 9M duration fact
        Fact("Revenues", date(2026, 1, 1), end, frozenset({("StatementBusinessSegmentsAxis", "CoreMember")}), 900.0, unit="usd"),
    ]
    res = XbrlDiscovery("co_s2", Known(), fiscal=_fiscal, open_discovery=True).discover(facts, end, "quarter")
    assert res.excluded["bookkeeping_axis"] == 1
    by_concept = {}
    for d in res.discoveries:
        if d.kind == "new_member":
            by_concept.setdefault(d.signature["concept"], []).append(d)
    assert len(by_concept["AssetsUnderManagement"]) == 2
    assert all(d.measure is None and d.classification_status == "unclassified" for d in by_concept["AssetsUnderManagement"])
    assert all(r.period_classification == "instant_point" for d in by_concept["AssetsUnderManagement"] for r in d.readings)
    rpo = by_concept["RemainingPerformanceObligation"][0]
    assert rpo.status == "open" and rpo.detail["reason"] == "single_member"
    elim = next(d for d in by_concept["Revenues"] if d.detail.get("member_role") == "elimination")
    assert elim.status == "held"
    core = next(d for d in by_concept["Revenues"] if "CoreMember" in str(d.signature.get("members")))
    assert core.readings[0].fiscal_period == "9M" and core.readings[0].period_classification == "standard_nine_months"
    assert "FairValueByFairValueHierarchyLevelAxis" in BOOKKEEPING_AXES


# --- 7. Open table discovery: "As of" instants, %, bps, x ratios, non-revenue tables ---------------------------------

def test_open_table_discovery_instants_percentages_bps_and_unclassified_tables():
    html = b"""<html><body>
    <h3>Balance Sheet Highlights</h3>
    <table>
      <tr><td></td><td>As of September 30, 2026</td><td>As of December 31, 2025</td></tr>
      <tr><td>Assets under management</td><td>$1,200</td><td>$1,050</td></tr>
      <tr><td>Occupancy rate</td><td>94.5%</td><td>92.1%</td></tr>
      <tr><td>Net interest margin change</td><td>12 bps</td><td>-4 bps</td></tr>
      <tr><td>Leverage ratio</td><td>2.4x</td><td>2.7x</td></tr>
    </table>
    <h3>Payers:</h3>
    <table>
      <tr><td></td><td>Three Months Ended September 30, 2026</td></tr>
      <tr><td>Payers:</td><td></td></tr>
      <tr><td>Active payers</td><td>10,200</td></tr>
      <tr><td>Total</td><td>10,200</td></tr>
    </table>
    <h3>Executive Compensation</h3>
    <table>
      <tr><td></td><td>As of September 30, 2026</td></tr>
      <tr><td>CEO Salary</td><td>$1,000</td></tr>
      <tr><td>Bonus</td><td>$500</td></tr>
    </table>
    </body></html>"""
    parsed = parse_document(html, URL)
    doc = _doc(html)
    first_table = next(iter(parsed.tables.values()))
    cols = column_periods(first_table, include_instants=True)
    assert [(c.end.isoformat(), c.instant) for c in cols] == [("2026-09-30", True), ("2025-12-31", True)]

    found, _ = TableDiscovery("co_s2", Known(), _fiscal, doc, html, (doc.payload(),),
                              open_discovery=True).discover(parsed)
    by_label = {d.label: d for d in found}
    assert "CEO Salary" not in by_label
    assert by_label["Assets under management"].measure is None
    assert by_label["Assets under management"].classification_status == "unclassified"
    assert by_label["Assets under management"].readings[0].period_classification == "instant_point"
    assert by_label["Occupancy rate"].readings[0].unit == "percent"
    assert by_label["Occupancy rate"].readings[0].unit_descriptor["category"] == "percentage"
    assert by_label["Net interest margin change"].readings[0].unit == "bps"
    assert by_label["Leverage ratio"].readings[0].unit == "ratio"
    assert by_label["Active payers"].status == "open"


# --- 8. Open sentence discovery: multi-currency, static disclosures, no forced revenue -------------------------------

def test_open_sentence_discovery_multi_currency_static_and_no_forced_revenue():
    html = (
        "<html><head><meta charset='utf-8'></head><body>"
        "<p>As of September 30, 2026: "
        "•Assets under management was $10.5 trillion. "
        "•European orders reached €4.2 billion. "
        "•Active customers reached 12.4 million. "
        "•Occupancy was 98.4%. "
        "•Widget metric stood at £1.3 billion. "
        "•Cloud revenue grew 15% to approximately $2.0 billion.</p>"
        "</body></html>"
    ).encode("utf-8")
    parsed = parse_document(html, URL)
    doc = _doc(html)
    found = metric_sentences(parsed, "co_s2", _fiscal, source=doc, raw=html, documents=(doc.payload(),))
    by_label = {d.label: d for d in found}
    assert by_label["Assets under management"].readings[0].value == 10_500_000_000_000
    assert by_label["Assets under management"].readings[0].currency == "USD"
    assert by_label["European orders"].readings[0].currency == "EUR"
    assert by_label["European orders"].readings[0].value == 4_200_000_000
    assert by_label["Active customers"].readings[0].unit == "count"
    assert by_label["Active customers"].readings[0].value == 12_400_000
    assert by_label["Occupancy"].readings[0].unit == "percent"
    assert by_label["Occupancy"].readings[0].value == Decimal("98.4")
    # Unfamiliar measure stays None (unclassified) — never forced to "revenue"!
    assert by_label["Widget metric"].measure is None
    assert by_label["Widget metric"].classification_status == "unclassified"
    assert by_label["Widget metric"].readings[0].currency == "GBP"
    # Hedged sentence still excluded.
    assert "Cloud revenue" not in by_label


# --- 9. S2 open serializer sections (contract_version = 3) -----------------------------------------------------------

def test_s2_publication_request_sections_and_invariants():
    manifest = {"families": sorted(FDT_V1_MEASURE_FAMILIES)}
    tv = taxonomy_version("fdt.v1.0.0", manifest, "owner:alice")
    ts = taxonomy_version_state("fdt.v1.0.0", "active", "owner:alice")
    ca_uncls = classification_assertion(
        "co_s2", "met_1", "fdt.v1.0.0", "unclassified", "provisional", "resolver:s2", DOC_TIME,
        unclassified_reason="novel_disclosure", evidence_ids=["&q1"],
    )
    ann = entity_annotation("co_s2", "ent_1", "satellite_constellation", "resolver:s2",
                            known_from=DOC_TIME, known_from_precision="second")
    req = PublicationRequest(run_id="r_s2", job="classify", filing=ACC)
    req.add_taxonomy_version(tv)
    req.add_taxonomy_version_state(ts)
    req.add_classification_assertion(ca_uncls)
    req.add_entity_annotation(ann)
    built = req.build()
    assert built["contract_version"] == 3
    assert built["taxonomy_versions"][0]["taxonomy_version"] == "fdt.v1.0.0"
    assert built["taxonomy_version_states"][0]["state"] == "active"
    assert built["classification_assertions"][0]["classification_status"] == "unclassified"
    assert "primary_measure_family" not in built["classification_assertions"][0]
    assert built["entity_annotations"][0]["entity_scope_code"] == "satellite_constellation"

    # Sentinel 'unclassified' family rejected; non-owner taxonomy rejected; unpaired precision rejected.
    with pytest.raises(ValueError):
        classification_assertion("co_s2", "met_1", "fdt.v1.0.0", "classified", "provisional", "resolver:s2",
                                 DOC_TIME, primary_measure_family="unclassified")
    with pytest.raises(ValueError):
        taxonomy_version("fdt.v1.0.0", manifest, "model:deepseek")
    with pytest.raises(ValueError):
        entity_annotation("co_s2", "ent_1", "vessel", "resolver:s2",
                          known_from=DOC_TIME, known_from_precision="unknown")


# --- 10. CRI-01 Part 1: missing metadata fails closed (no "revenue"/"entity" defaults) -------------------------------

def test_cri_01_missing_metadata_does_not_default_to_revenue_or_entity():
    doc = _doc()

    class _FakeDoc:
        company_id = "co_s2"
        accession = ACC
        form = "10-Q"
        accepted = DOC_TIME
        raw = b"<html><body><p>Alpha was renamed Beta.</p></body></html>"
        registration = doc

    inputs = build_runtime_identity_inputs(
        "co_s2", RegistryView("co_s2"),
        [{"from_series": [{"group_key": "g", "kpi_key": "alpha"}],
          "to_series": [{"group_key": "g", "kpi_key": "beta"}],
          "decision": {"old_label": "Alpha", "new_label": "Beta"}}],
        _FakeDoc(), [], [], effective_from={"fiscal_year": "2026", "fiscal_period": "Q3"}, fiscal_year_end="1231",
    )
    assert len(inputs) == 1
    q = inputs[0].question
    assert q.measure is None
    assert q.subject_kind is None
    assert q.subject_context.measure_family is None
    assert q.subject_context.subject_kind is None
    assert not q.subject_context.valid_measure
    assert not q.subject_context.valid_subject_kind


# --- 11. Equal-number consolidating hold removed (run.py) -------------------------------------------------------------

def test_equal_number_never_holds_table_row_as_consolidating():
    from kpi_extractor.discovery import run as disc_run
    from kpi_extractor.discovery.xbrl import XbrlResult

    html = b"""<html><body>
    <table>
      <tr><td></td><td>Three Months Ended September 30, 2026</td></tr>
      <tr><td>(In millions)</td><td></td></tr>
      <tr><td>Revenue:</td><td></td></tr>
      <tr><td>Alpha</td><td>$500</td></tr>
      <tr><td>Beta</td><td>$500</td></tr>
      <tr><td>Total revenue</td><td>$1,000</td></tr>
    </table></body></html>"""
    doc = _doc(html)

    class _FakeFiling:
        company_id = "co_s2"
        form = "10-Q"
        period_end = date(2026, 9, 30)
        facts = [Fact("Revenues", date(2026, 7, 1), date(2026, 9, 30),
                      frozenset({("ConsolidationItemsAxis", "CorporateNonSegmentMember")}), 500_000_000.0)]
        raw = html
        registration = doc
        parsed = parse_document(html, URL)
        inline_cells = {}
        fiscal = staticmethod(_fiscal)
        label = staticmethod(lambda m: None)
        fact_evidence = staticmethod(lambda f: ((), ()))

    outcome = disc_run.process_filing(_FakeFiling(), Known(), sentences=False)
    alpha = next(d for d in outcome.discoveries if d.kind == "new_table_metric" and d.label == "Alpha")
    assert alpha.status == "open", f"equal-number consolidating match falsely held Alpha: {alpha.reasons}"


# --- 12. Independent Review regressions (non-currency default, SQL-valid quotes, reversal annotations) ---------------

def test_non_currency_reading_with_none_unit_does_not_default_to_usd():
    doc = _doc()
    ev = _xbrl_ev(doc, "ex:ActiveVessels", {"ex:FleetAxis": "ex:CruiseMember"}, "28",
                  unit_ref="vessels", unit="ex:vessels")
    disc = Discovery(
        "new_member", "co_s2",
        {"source": "xbrl", "concept": "ex:ActiveVessels", "members": {"FleetAxis": "CruiseMember"}},
        "Cruise Fleet", "axis:FleetAxis:ActiveVessels", "operating_statistic", "vessel", doc.document_ref,
        [Reading("2026", "Q3", "2026-09-30", 28, (ev,), (doc.payload(),), "current", doc.disclosed_at,
                 unit=None, currency=None)],
        unit="count",
    )
    q = printing_quote(disc, "co_s2")
    assert q is not None
    est = Establisher("co_s2", RegistryView("co_s2"), Known(), source_anchored_keys=True).establish(
        [disc], run_id="r_noncur", job="discover", filing=ACC, documents=[doc.payload()],
        definition_quotes={disc.candidate_id: q},
    )
    assert est.request is not None, est.problems
    obs = est.request["observations"][0]
    assert obs["unit"] == "count"
    assert obs["currency"] is None


def test_printing_quote_skips_sql_invalid_xbrl_and_page_locators():
    doc = _doc()
    bad_xbrl = Evidence(
        locator=XbrlLocator(concept="Revenues", dimensions=None, period={"instant": "2026-09-30"},
                            context_ref=None, unit_ref="usd", unit="iso4217:USD", decimals="0"),
        printed_text="100", reader="xbrl", reader_version="v2", reader_config=f"sha256:{sha256_hex('x')}",
        source_published_at=doc.disclosed_at, source_published_precision="second", source_published_confidence="source",
        completeness="reproducible", document_ref=doc.document_ref, accession=doc.accession, document=doc.document,
        document_sha256=doc.content_sha256, verification=Verification("100", "v2"),
    )
    bad_xbrl_no_ctx = Evidence(
        locator=XbrlLocator(concept="us-gaap:Revenues", dimensions=None, period={"instant": "2026-09-30"},
                            context_ref=None, unit_ref="usd", unit="iso4217:USD", decimals="0"),
        printed_text="100", reader="xbrl", reader_version="v2", reader_config=f"sha256:{sha256_hex('x')}",
        source_published_at=doc.disclosed_at, source_published_precision="second", source_published_confidence="source",
        completeness="reproducible", document_ref=doc.document_ref, accession=doc.accession, document=doc.document,
        document_sha256=doc.content_sha256, verification=Verification("100", "v2"),
    )
    bad_page = Evidence(
        locator=PageLocator(space="pdf_points", page_size={"width": 612, "height": 792}, origin="top_left",
                            bbox=(10.0, 20.0, 100.0, 40.0), label={"series": "A"}, value_source="text_layer",
                            readers=(PageReader("pdf", "1.0", "text"),), page=None),
        printed_text="100", reader="pdf", reader_version="1.0", reader_config=f"sha256:{sha256_hex('p')}",
        source_published_at=doc.disclosed_at, source_published_precision="second", source_published_confidence="source",
        completeness="reproducible", document_ref=doc.document_ref, accession=doc.accession, document=doc.document,
        document_sha256=doc.content_sha256, verification=Verification("100", "1.0"),
    )
    bad_page_no_bbox = Evidence(
        locator=PageLocator(space="pdf_points", page_size={"width": 612, "height": 792}, origin="top_left",
                            bbox=(), label={"series": "A"}, value_source="text_layer",
                            readers=(PageReader("pdf", "1.0", "text"),), page=2),
        printed_text="100", reader="pdf", reader_version="1.0", reader_config=f"sha256:{sha256_hex('p2')}",
        source_published_at=doc.disclosed_at, source_published_precision="second", source_published_confidence="source",
        completeness="reproducible", document_ref=doc.document_ref, accession=doc.accession, document=doc.document,
        document_sha256=doc.content_sha256, verification=Verification("100", "1.0"),
    )
    good_xbrl = _xbrl_ev(doc, "us-gaap:Revenues", None, "100")
    base = Discovery("new_member", "co_s2", {"source": "xbrl", "concept": "us-gaap:Revenues", "members": {}},
                     "Rev", "g", None, None, doc.document_ref,
                     [Reading("2026", "Q3", "2026-09-30", 100, (bad_xbrl, bad_xbrl_no_ctx, bad_page, bad_page_no_bbox),
                              (doc.payload(),), "current")])
    assert printing_quote(base, "co_s2") is None
    with_good = replace(base, readings=[replace(base.readings[0], evidence=(bad_xbrl, bad_page, bad_page_no_bbox, good_xbrl))])
    q = printing_quote(with_good, "co_s2")
    assert q is not None and q.kind == "xbrl"
    assert q.locator["concept"] == "us-gaap:Revenues" and q.locator["context_ref"] == "c1"
    assert "dimensions" in q.locator and isinstance(q.locator["dimensions"], dict)


def test_entity_annotation_reversal_markers_and_validation():
    orig = entity_annotation("co_s2", "ent_1", "vessel", "resolver:s2",
                             known_from=DOC_TIME, known_from_precision="second")
    rev = entity_annotation(
        "co_s2", "ent_1", None, "resolver:s2",
        reverses=orig["annotation_id"], reversal_kind="quotiva_correction",
        reversal_reason="superseded scope classification",
        known_from=DOC_TIME, known_from_precision="second",
    )
    assert "entity_scope_code" not in rev
    assert rev["reverses"] == orig["annotation_id"]
    assert rev["reversal_kind"] == "quotiva_correction"
    req = PublicationRequest(run_id="r_rev", job="classify", filing=ACC)
    req.add_entity_annotation(orig)
    req.add_entity_annotation(rev)
    built = req.build()
    assert len(built["entity_annotations"]) == 2
    assert "entity_scope_code" not in built["entity_annotations"][1]

    # Reject invalid reversal combinations matching Backend SQL CHECKs.
    with pytest.raises(ValueError):
        entity_annotation("co_s2", "ent_1", "vessel", "resolver:s2",
                          reverses=orig["annotation_id"], reversal_kind="quotiva_correction",
                          reversal_reason="scope must be null on reversal")
    with pytest.raises(ValueError):
        entity_annotation("co_s2", "ent_1", None, "resolver:s2",
                          reverses=orig["annotation_id"], reversal_kind="invalid_kind", reversal_reason="bad kind")
    with pytest.raises(ValueError):
        entity_annotation("co_s2", "ent_1", None, "resolver:s2",
                          reverses=orig["annotation_id"], reversal_kind="quotiva_correction", reversal_reason="   ")
    with pytest.raises(ValueError):
        entity_annotation("co_s2", "ent_1", None, "resolver:s2")


def test_source_metric_key_stable_across_unit_code_reclassification():
    doc = _doc()
    ev = _xbrl_ev(doc, "ex:Throughput", {"ex:RegionAxis": "ex:NaMember"}, "50")
    d1 = Discovery("new_member", "co_s2", {"source": "xbrl", "concept": "ex:Throughput", "members": {"RegionAxis": "NaMember"}},
                   "NA Throughput", "g", None, None, doc.document_ref, [Reading("2026", "Q3", "2026-09-30", 50, (ev,), (doc.payload(),), "current")],
                   unit="petabytes",
                   unit_descriptor={"unit_status": "issuer_specific", "category": "issuer_specific",
                                    "unit_code": "pb_raw", "original_source_representation": "PB processed"})
    d2 = replace(d1, unit_descriptor={**d1.unit_descriptor, "unit_code": "petabytes_processed"})
    assert source_metric_key_of(d1) == source_metric_key_of(d2)


def test_runtime_identity_propagates_canonical_metric_and_candidate_quotes():
    doc = _doc()

    class _FakeDoc:
        company_id = "co_s2"
        accession = ACC
        form = "10-Q"
        accepted = DOC_TIME
        raw = b"<html><body><p>Alpha renamed Beta.</p></body></html>"
        registration = doc

    inputs = build_runtime_identity_inputs(
        "co_s2", RegistryView("co_s2"),
        [{"from_series": [{"group_key": "g", "kpi_key": "alpha"}],
          "to_series": [{"group_key": "g", "kpi_key": "beta"}],
          "decision": {"old_label": "Alpha", "new_label": "Beta",
                       "measure": "profitability", "canonical_metric": "adjusted_ebitda",
                       "subject_kind": "metric"}}],
        _FakeDoc(), [], [], effective_from={"fiscal_year": "2026", "fiscal_period": "Q3"}, fiscal_year_end="1231",
    )
    assert inputs[0].question.canonical_metric == "adjusted_ebitda"

    ev = _xbrl_ev(doc, "ex:CustomMetric", {"ex:Axis": "ex:M1"}, "77")
    d = Discovery("new_member", "co_s2", {"source": "xbrl", "concept": "ex:CustomMetric", "members": {"Axis": "M1"}},
                  "M1", "g", None, None, doc.document_ref, [Reading("2026", "Q3", "2026-09-30", 77, (ev,), (doc.payload(),), "current")])
    q = printing_quote(d, "co_s2")
    assert q is not None
    phase_a = establish_candidates("co_s2", [d], run_id="r_q", job="phase_a", filing=ACC,
                                   documents=[doc.payload()], quotes=[q])
    assert phase_a["candidates"][0]["evidence_ids"] == [q.token]
    assert phase_a["candidate_states"][0]["evidence_ids"] == [q.token]
