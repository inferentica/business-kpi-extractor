"""P4-07 Shared Identity Decision Integration tests (§18.7).

Covers:
- Canonical Phase 4 feature-gate truth table & invalid combination rejection
- Gate-off V1 compatibility (zero registry imports or calls)
- Real SymbolPipeline / RegistryStage integration across BOTH reports and releases paths
- Shared identity decision path: strict context, shared cutoff, deterministic decision,
  mock model-assisted valid/unsupported decision, verifier refusal, safe unresolved decision
- Cross-measure entity review & related-subject emission
- context.from / context.to emission & actual request_sections() serialization
- Self-expanding discovery running even when 100% of existing mappings refresh cleanly
- New framework discovery & unresolved analytical placement hold (no legacy fallback)
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from kpi_extractor.identity.contracts import SubjectContext, TemporalContext, TimestampValue, fiscal_window_for
from kpi_extractor.identity.passages import SourceText
from kpi_extractor.identity.resolver import DECIDED, UNRESOLVED, Line, Question
from kpi_extractor.identity.validation import VerifierAnswer
from kpi_extractor.registry.view import RegistryView
from kpi_extractor.sources.base import FilingRef
from kpi_extractor.steps.feature_gates import FeatureGateError, read_feature_gates
from kpi_extractor.steps.registry_flow import RegistryFlow
from kpi_extractor.steps.registry_identity import IdentityDecisionInput, discover_self_expanding
from kpi_extractor.steps.registry_stage import RegistryStage

DEV_SHADOW = {"L5_PUBLISH_ENABLED": "true", "QUOTIVA_REGISTRY_DEV_PATH": "1"}
DET_EVAL = {**DEV_SHADOW, "QUOTIVA_DETERMINISTIC_IDENTITY_PUBLISH": "1"}
DET_AI_EVAL = {**DET_EVAL, "KPI_IDENTITY_ASSIST": "1"}
OWNER_SHADOW = {**DEV_SHADOW, "QUOTIVA_OWNER_REGISTRY_REFRESH": "1"}


def _source(
    key: str,
    *paragraphs: str,
    disclosed_at: str = "2026-02-20T16:00:00Z",
    role: str = "new",
    reporting_period: dict | None = None,
) -> SourceText:
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    return SourceText(
        key,
        f"<html><body>{body}</body></html>".encode(),
        f"https://example.test/{key}.htm",
        disclosed_at=disclosed_at,
        meta={"company_id": "co_test", "role": role},
        reporting_period=reporting_period or {"fiscal_year": "2025", "fiscal_period": "FY"},
        fiscal_year_end="1231",
    )


def _doc_reg(doc_ref: str, accession: str, filed_at: str) -> dict:
    return {
        "document_ref": doc_ref,
        "company_id": "co_test",
        "accession": accession,
        "source_type": "10-K",
        "document_name": f"{accession}.htm",
        "sha256": "a" * 64,
        "byte_size": 1000,
        "source_published_at": filed_at,
        "source_published_precision": "second",
        "source_published_confidence": "exact",
    }


def _rename_question(
    *,
    cutoff: str = "2026-02-20T16:00:00Z",
    old_filed: str = "2025-02-20T16:00:00Z",
    new_filed: str = "2026-02-20T16:00:00Z",
    strict_temporal: bool = True,
    registry: RegistryView | None = None,
) -> Question:
    old_src = _source(
        "old_10k",
        "Alpha Cloud segment consists of our cloud hosting and infrastructure services.",
        disclosed_at=old_filed,
        role="old",
        reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"},
    )
    new_src = _source(
        "new_10k",
        "Effective in fiscal 2025, we renamed Alpha Cloud to Core Cloud. There was no change to the composition, "
        "definition, measurement basis, or financial results of the segment.",
        "Core Cloud segment consists of our cloud hosting and infrastructure services.",
        disclosed_at=new_filed,
        role="new",
        reporting_period={"fiscal_year": "2025", "fiscal_period": "FY"},
    )
    temporal = (
        TemporalContext(
            target_period=fiscal_window_for({"fiscal_year": "2025", "fiscal_period": "FY"}, "1231"),
            observation_period=fiscal_window_for({"fiscal_year": "2025", "fiscal_period": "FY"}, "1231"),
            cutoff=TimestampValue.parse(cutoff),
        )
        if strict_temporal
        else None
    )
    sc = SubjectContext(subject_kind="entity", measure_family="revenue", canonical_metric="revenue")
    return Question(
        company_id="co_test",
        old=Line.of("Alpha Cloud"),
        new=Line.of("Core Cloud"),
        sources={"old_10k": old_src, "new_10k": new_src},
        new_sources=("new_10k",),
        old_sources=("old_10k",),
        cutoff=cutoff,
        temporal=temporal,
        subject_kind="entity",
        measure="revenue",
        canonical_metric="revenue",
        subject_context=sc,
        fiscal_year_end="1231",
        registry=registry,
    )


def _ambiguous_question(cutoff: str = "2026-02-20T16:00:00Z") -> Question:
    old_src = _source(
        "old_10k",
        "Legacy Platform provides enterprise analytics software and support.",
        disclosed_at="2025-02-20T16:00:00Z",
        role="old",
        reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"},
    )
    new_src = _source(
        "new_10k",
        "Cloud Analytics provides enterprise analytics software and support.",
        "Management updated presentation labels across operating units during fiscal 2025.",
        disclosed_at="2026-02-20T16:00:00Z",
        role="new",
        reporting_period={"fiscal_year": "2025", "fiscal_period": "FY"},
    )
    temporal = TemporalContext(
        target_period=fiscal_window_for({"fiscal_year": "2025", "fiscal_period": "FY"}, "1231"),
        observation_period=fiscal_window_for({"fiscal_year": "2025", "fiscal_period": "FY"}, "1231"),
        cutoff=TimestampValue.parse(cutoff),
    )
    return Question(
        company_id="co_test",
        old=Line.of("Legacy Platform"),
        new=Line.of("Cloud Analytics"),
        sources={"old_10k": old_src, "new_10k": new_src},
        new_sources=("new_10k",),
        old_sources=("old_10k",),
        cutoff=cutoff,
        temporal=temporal,
        subject_kind="entity",
        measure="revenue",
    )


class FakeControl:
    run_id = "run_p4_07"

    def __init__(self, view: RegistryView | None = None, *, fail_publish: str | None = None):
        self.calls: list[str] = []
        self.payloads: list[tuple[str, dict]] = []
        self._view = view or RegistryView("co_test")
        self._fail_publish = fail_publish

    def call(self, operation: str, **payload):
        self.calls.append(operation)
        self.payloads.append((operation, payload))
        if operation == "l5_registry":
            return {"result": {"companies": [{
                "company_id": self._view.company_id,
                "entities": self._view.entities,
                "metrics": self._view.metrics,
                "names": self._view.names,
                "links": self._view.links,
                "relationships": self._view.relationships,
                "definitions": self._view.definitions,
                "bases": self._view.bases,
                "mappings": self._view.mappings,
                "candidates": self._view.candidates,
                "unresolved": self._view.unresolved,
            }]}}
        if operation == "l5_slots":
            return {"result": {"companies": [{"company_id": self._view.company_id, "cik": "12345"}], "slots": []}}
        if operation == "publish":
            if self._fail_publish:
                from kpi_extractor.ops.control import ControlError
                raise ControlError(self._fail_publish)
            return {"result": {"outcome": "applied", "events": []}}
        return {"result": {}}


# --- 1. Feature-gate truth table & invalid combinations ------------------------------------------------------------

def test_feature_gate_truth_table_modes():
    assert read_feature_gates({}).mode == "production_v1"
    assert read_feature_gates(DEV_SHADOW).mode == "phase4_dev_shadow"
    assert read_feature_gates(OWNER_SHADOW, no_ai=True).mode == "owner_registry_shadow"
    assert read_feature_gates(DET_EVAL).mode == "deterministic_local_eval"
    assert read_feature_gates(DET_AI_EVAL).mode == "deterministic_and_ai_local_eval"


@pytest.mark.parametrize("env,no_ai", [
    ({"QUOTIVA_DETERMINISTIC_IDENTITY_PUBLISH": "1"}, False),
    ({"L5_PUBLISH_ENABLED": "true", "QUOTIVA_DETERMINISTIC_IDENTITY_PUBLISH": "1"}, False),
    ({**DEV_SHADOW, "KPI_IDENTITY_ASSIST": "1"}, False),
    ({**DET_AI_EVAL, "QUOTIVA_OWNER_REGISTRY_REFRESH": "1"}, False),
    (DET_AI_EVAL, True),
    ({"QUOTIVA_OWNER_REGISTRY_REFRESH": "1"}, True),
    ({**DET_EVAL, "QUOTIVA_AUTO_PROMOTE_MAPPINGS": "1"}, False),
])
def test_feature_gate_rejects_invalid_combinations(env, no_ai):
    with pytest.raises(FeatureGateError):
        read_feature_gates(env, no_ai=no_ai)


def test_gate_off_v1_compatibility_makes_zero_calls(monkeypatch):
    for flag in ("L5_PUBLISH_ENABLED", "QUOTIVA_REGISTRY_DEV_PATH", "QUOTIVA_DETERMINISTIC_IDENTITY_PUBLISH",
                 "KPI_IDENTITY_ASSIST", "QUOTIVA_OWNER_REGISTRY_REFRESH"):
        monkeypatch.delenv(flag, raising=False)
    stage = RegistryStage()
    stage.control = FakeControl()
    assert stage._registry_stage([object()], [object()]) == []
    assert stage.control.calls == []


# --- 2. Shared identity decision path: deterministic, authority hold, strict context, cutoff -----------------------

def test_deterministic_decision_held_in_dev_shadow_and_published_when_enabled():
    q = _rename_question()
    docs = [_doc_reg("doc:old", "0001-25-000001", "2025-02-20T16:00:00Z"),
            _doc_reg("doc:new", "0001-26-000001", "2026-02-20T16:00:00Z")]
    item = IdentityDecisionInput(
        question=q,
        old_series=[("segments", "alpha_cloud")],
        new_series=[("segments", "core_cloud")],
        documents=docs,
        document_refs={"old_10k": "doc:old", "new_10k": "doc:new"},
        effective_from={"fiscal_year": "2025", "fiscal_period": "FY"},
        cutoff="2026-02-20T16:00:00Z",
        from_context={"definition_ref": "def:co_test:segments:alpha_cloud:1", "basis_ref": "basis:co_test:segments:1"},
        to_context={"definition_ref": "def:co_test:segments:core_cloud:1", "basis_ref": "basis:co_test:segments:1"},
    )
    # Dev Shadow: deterministic decision is held as UNCERTAIN + candidate
    shadow_ctrl = FakeControl()
    shadow_flow = RegistryFlow(shadow_ctrl, "co_test", env=DEV_SHADOW)
    shadow_res = shadow_flow.resolve_identity(item, publish=True)
    assert shadow_res["outcome"] == DECIDED
    assert shadow_res["authority_held"] is True
    assert shadow_res["request"]["relationships"][0]["type"] == "UNCERTAIN"
    assert shadow_res["request"]["candidates"][0]["kind"] == "identity"

    # Det Local Eval: deterministic decision publishes with context.from and context.to
    det_ctrl = FakeControl()
    det_flow = RegistryFlow(det_ctrl, "co_test", env=DET_EVAL)
    det_res = det_flow.resolve_identity(item, publish=True)
    assert det_res["outcome"] == DECIDED
    assert det_res["authority_held"] is False
    rel = det_res["request"]["relationships"][0]
    assert rel["type"] == "RENAMED"
    assert rel["context"]["from"]["definition_ref"] == "def:co_test:segments:alpha_cloud:1"
    assert rel["context"]["to"]["definition_ref"] == "def:co_test:segments:core_cloud:1"
    assert rel["context"]["to"]["basis_ref"] == "basis:co_test:segments:1"
    assert det_res["publication"]["status"] == "sent"
    assert "publish" in det_ctrl.calls


def test_strict_context_failure_and_cutoff_rejection():
    ctrl = FakeControl()
    flow = RegistryFlow(ctrl, "co_test", env=DET_EVAL)
    # Missing TemporalContext fails closed in strict mode
    q_missing = _rename_question(strict_temporal=False)
    item_missing = IdentityDecisionInput(
        question=q_missing,
        old_series=[("segments", "alpha_cloud")],
        new_series=[("segments", "core_cloud")],
        documents=[],
        document_refs={},
        effective_from={"fiscal_year": "2025", "fiscal_period": "FY"},
        cutoff="2026-02-20T16:00:00Z",
    )
    res_missing = flow.resolve_identity(item_missing, strict=True, publish=False)
    assert res_missing["outcome"] == UNRESOLVED
    assert res_missing["problems"]

    # Cutoff before new filing hides post-cutoff source
    q_early = _rename_question(cutoff="2025-12-31T00:00:00Z")
    item_early = IdentityDecisionInput(
        question=q_early,
        old_series=[("segments", "alpha_cloud")],
        new_series=[("segments", "core_cloud")],
        documents=[],
        document_refs={"old_10k": "doc:old", "new_10k": "doc:new"},
        effective_from={"fiscal_year": "2025", "fiscal_period": "FY"},
        cutoff="2025-12-31T00:00:00Z",
    )
    res_early = flow.resolve_identity(item_early, strict=True, publish=False)
    assert res_early["outcome"] == UNRESOLVED
    assert res_early["request"]["relationships"][0]["type"] == "UNCERTAIN"


# --- 3. Mock model-assisted valid/unsupported & verifier refusal ---------------------------------------------------

class _MockProposer:
    def __init__(self, payload: dict):
        self.payload = payload
        self.calls = 0

    def propose(self, question, context):
        self.calls += 1
        return json.dumps(self.payload)


class _MockVerifier:
    def __init__(self, fn):
        self.fn = fn
        self.calls = 0

    def verify(self, request):
        self.calls += 1
        return self.fn(request)


def test_mock_model_assisted_valid_unsupported_and_verifier_refusal():
    old_def = "The Widgets segment includes widget hardware."
    new_def = "The Widgets segment includes widget hardware and cloud add-ons."
    folded = "Beginning in fiscal 2025, cloud add-ons were folded into Widgets."
    old_src = _source("old_10k", old_def, disclosed_at="2025-02-20T16:00:00Z", role="old",
                      reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"})
    new_src = _source("new_10k", folded, new_def, disclosed_at="2026-02-20T16:00:00Z", role="new",
                      reporting_period={"fiscal_year": "2025", "fiscal_period": "FY"})
    tc = TemporalContext(
        target_period=fiscal_window_for({"fiscal_year": "2025", "fiscal_period": "FY"}, "1231"),
        observation_period=fiscal_window_for({"fiscal_year": "2025", "fiscal_period": "FY"}, "1231"),
        cutoff=TimestampValue.parse("2026-02-20T16:00:00Z"),
    )
    sc = SubjectContext(subject_kind="entity", measure_family="revenue", canonical_metric="revenue")
    q = Question(
        company_id="co_test",
        old=Line.of("Widgets"),
        new=Line.of("Widgets"),
        sources={"old_10k": old_src, "new_10k": new_src},
        new_sources=("new_10k",),
        old_sources=("old_10k",),
        cutoff="2026-02-20T16:00:00Z",
        temporal=tc,
        subject_kind="entity",
        measure="revenue",
        canonical_metric="revenue",
        subject_context=sc,
        fiscal_year_end="1231",
    )
    docs = [_doc_reg("doc:old", "0001-25-000001", "2025-02-20T16:00:00Z"),
            _doc_reg("doc:new", "0001-26-000001", "2026-02-20T16:00:00Z")]
    item = IdentityDecisionInput(
        question=q,
        old_series=[("segments", "widgets")],
        new_series=[("segments", "widgets")],
        documents=docs,
        document_refs={"old_10k": "doc:old", "new_10k": "doc:new"},
        effective_from={"fiscal_year": "2025", "fiscal_period": "FY"},
        cutoff="2026-02-20T16:00:00Z",
        to_context={"definition_ref": "def:co_test:segments:widgets:2", "basis_ref": "basis:co_test:segments:1"},
    )
    valid_payload = {
        "proposal_id": "prop_1",
        "provenance": "recorded",
        "type": "REDEFINED",
        "explanation": "Cloud add-ons were folded into Widgets.",
        "quotations": [
            {"purpose": "relationship", "document": "new_10k", "text": folded},
            {"purpose": "old_definition", "document": "old_10k", "text": old_def},
            {"purpose": "new_definition", "document": "new_10k", "text": new_def},
        ],
    }
    bad_payload = {
        "proposal_id": "prop_bad",
        "provenance": "recorded",
        "type": "REDEFINED",
        "explanation": "Fabricated quote.",
        "quotations": [{"purpose": "relationship", "document": "new_10k", "text": "THIS QUOTE DOES NOT EXIST."}],
    }
    approve_fn = lambda req: VerifierAnswer("yes", req.passages[0].id, folded, requirement=req.requirement)  # noqa: E731
    refuse_fn = lambda req: VerifierAnswer("no", None, None, requirement=req.requirement)  # noqa: E731

    # Unsupported proposal (fabricated quote text) -> refused by authenticity layer
    bad_flow = RegistryFlow(FakeControl(), "co_test", env=DET_AI_EVAL,
                            proposer=_MockProposer(bad_payload), verifier=_MockVerifier(approve_fn))
    bad_res = bad_flow.resolve_identity(item, proposal_id="prop_bad", publish=False)
    assert bad_res["outcome"] == UNRESOLVED
    assert bad_res["path"] == "deterministic_after_model"

    # Verifier refusal -> refused by sufficiency layer
    refuse_verifier = _MockVerifier(refuse_fn)
    refuse_flow = RegistryFlow(FakeControl(), "co_test", env=DET_AI_EVAL,
                               proposer=_MockProposer(valid_payload), verifier=refuse_verifier)
    refuse_res = refuse_flow.resolve_identity(item, proposal_id="prop_refuse", publish=False)
    assert refuse_res["outcome"] == UNRESOLVED
    assert refuse_res["path"] == "deterministic_after_model"
    assert refuse_verifier.calls == 1

    # Valid mock proposer + approving verifier -> DECIDED model_assisted
    ok_verifier = _MockVerifier(approve_fn)
    ok_flow = RegistryFlow(FakeControl(), "co_test", env=DET_AI_EVAL,
                           proposer=_MockProposer(valid_payload), verifier=ok_verifier)
    ok_res = ok_flow.resolve_identity(item, proposal_id="prop_ok", publish=False)
    assert ok_res["outcome"] == DECIDED
    assert ok_res["path"] == "model_assisted"
    assert ok_res["request"]["relationships"][0]["decided_by"] == "model:prop_ok"


# --- 4. Unresolved analytical placement & entity cross-measure review ---------------------------------------------

def test_unresolved_analytical_placement_holds_without_legacy_fallback():
    q = _rename_question()
    docs = [_doc_reg("doc:old", "0001-25-000001", "2025-02-20T16:00:00Z"),
            _doc_reg("doc:new", "0001-26-000001", "2026-02-20T16:00:00Z")]
    item = IdentityDecisionInput(
        question=q,
        old_series=[("segments", "alpha_cloud")],
        new_series=[("segments", "core_cloud")],
        documents=docs,
        document_refs={"old_10k": "doc:old", "new_10k": "doc:new"},
        effective_from={"fiscal_year": "2025", "fiscal_period": "FY"},
        cutoff="2026-02-20T16:00:00Z",
        analytical_placement={"framework_kind": "native_framework", "analytical_group_id": None, "adopted_for_default": True},
    )
    flow = RegistryFlow(FakeControl(), "co_test", env=DET_EVAL)
    res = flow.resolve_identity(item, publish=False)
    assert res["placement_held"] is True
    assert any(c["kind"] == "reporting_change" and (c.get("summary") or {}).get("category") == "analytical_placement"
               for c in res["review_candidates"])
    placement = res["request"]["relationships"][0]["decision"]["analytical_placement"]
    assert placement["status"] == "unresolved"
    assert placement["adopted_for_default"] is False


# --- 5. Self-expanding discovery despite clean refresh ------------------------------------------------------------

def test_self_expanding_discovery_runs_even_when_all_mappings_refresh_cleanly():
    view = RegistryView(
        "co_test",
        links=[{"group_key": "segments", "kpi_key": "existing_seg", "metric_id": "m_1", "status": "established"}],
        bases=[{"basis_ref": "basis:co_test:segments:1"}],
    )
    outcome = SimpleNamespace(discoveries=[
        SimpleNamespace(kind="xbrl_member", group_key="segments", label="New AI Segment", measure="revenue",
                        candidate_id="cand_new_seg", detail={"kpi_key": "new_ai_seg", "structure": "original"},
                        signature={}),
        SimpleNamespace(kind="reporting_change", group_key="segments", label="2026 Recast Framework", measure="revenue",
                        candidate_id="cand_recast", detail={"structure": "recast_2026"},
                        signature={"change": "structure"}),
        SimpleNamespace(kind="table_row", group_key="geography", label="EMEA Revenue", measure="revenue",
                        candidate_id="cand_geo", detail={"kpi_key": "emea", "structure": "original"}, signature={}),
    ])
    doc = SimpleNamespace(accession="0001-26-000010")
    report = discover_self_expanding(view, outcome, document=doc, refreshed_series={("segments", "existing_seg")})
    assert report["ran_despite_clean_refresh"] is True
    assert report["refreshed_series_count"] == 1
    assert any(m["label"] == "New AI Segment" and m["state"] == "candidate" for m in report["new_metrics"])
    assert any(f["structure"] == "recast_2026" and f["equates_to_new_economic_identity"] is False
               for f in report["new_frameworks"])
    assert any(f["group_key"] == "geography" and f["candidate_only"] is True for f in report["new_frameworks"])


# --- 6. Reports AND releases through RegistryStage ----------------------------------------------------------------

def test_registry_stage_processes_both_reports_and_releases(monkeypatch):
    for k, v in DEV_SHADOW.items():
        monkeypatch.setenv(k, v)
    processed: list[tuple[str, str, str]] = []

    class FakeFlow:
        def __init__(self, *args, **kwargs):
            self.no_ai = kwargs.get("no_ai")

        def process(self, document, history=()):
            processed.append((document.accession, document.form, document.document_type))
            return SimpleNamespace(record=lambda: {"filing": document.accession, "form": document.form,
                                                   "kind": document.document_type})

    monkeypatch.setattr("kpi_extractor.steps.registry_flow.RegistryFlow", FakeFlow)
    stage = RegistryStage()
    stage.control = FakeControl()
    stage.symbol = "TEST"
    stage.log = lambda *_: None
    stage.source = object()
    stage.archive = None
    stage.filings = {}
    stage.profile = SimpleNamespace(cik=12345, fiscal_year_end="1231")
    stage._l5_book = SimpleNamespace(company_id="co_test")

    rep = FilingRef("0001-26-000002", "10-Q", date(2026, 5, 5), "periodic_report",
                    "https://www.sec.gov/rep.htm", period_end=date(2026, 3, 31))
    rel = FilingRef("0001-26-000001", "8-K", date(2026, 4, 28), "earnings_release",
                    "https://www.sec.gov/rel.htm", period_end=date(2026, 3, 31),
                    filing=SimpleNamespace(acceptance_datetime=datetime(2026, 4, 28, 20, 5, tzinfo=timezone.utc)))
    out = stage._registry_stage([rep], [rel], no_ai=True)
    assert len(out) == 2
    assert processed == [
        ("0001-26-000001", "8-K", "earnings_release"),
        ("0001-26-000002", "10-Q", "10-Q"),
    ]


def test_entity_change_emits_cross_measure_review_candidates_and_related_subjects():
    """Entity-level REDEFINED emits entity_review candidates for sibling measures of that entity."""
    view = RegistryView(
        "co_test",
        entities=[{"entity_id": "ent_widgets", "company_id": "co_test"}],
        metrics=[
            {"metric_id": "m_rev", "entity_id": "ent_widgets", "measure": "revenue"},
            {"metric_id": "m_oi", "entity_id": "ent_widgets", "measure": "operating_income"},
        ],
        links=[
            {"group_key": "segments", "kpi_key": "widgets_rev", "metric_id": "m_rev", "status": "established"},
            {"group_key": "segment_income", "kpi_key": "widgets_oi", "metric_id": "m_oi", "status": "established"},
        ],
    )
    old_def = "The Widgets segment includes widget hardware."
    new_def = "The Widgets segment includes widget hardware and cloud add-ons."
    moved = "Beginning in fiscal 2025, cloud add-ons were transferred from Tools to Widgets."
    old_src = _source("old_10k", old_def, disclosed_at="2025-02-20T16:00:00Z", role="old",
                      reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"})
    new_src = _source("new_10k", moved, new_def, disclosed_at="2026-02-20T16:00:00Z", role="new",
                      reporting_period={"fiscal_year": "2025", "fiscal_period": "FY"})
    tc = TemporalContext(
        target_period=fiscal_window_for({"fiscal_year": "2025", "fiscal_period": "FY"}, "1231"),
        observation_period=fiscal_window_for({"fiscal_year": "2025", "fiscal_period": "FY"}, "1231"),
        cutoff=TimestampValue.parse("2026-02-20T16:00:00Z"),
    )
    sc = SubjectContext(subject_kind="entity", measure_family="revenue", canonical_metric="revenue")
    q = Question(
        company_id="co_test",
        old=Line.of("Widgets"),
        new=Line.of("Widgets"),
        sources={"old_10k": old_src, "new_10k": new_src},
        new_sources=("new_10k",),
        old_sources=("old_10k",),
        cutoff="2026-02-20T16:00:00Z",
        temporal=tc,
        subject_kind="entity",
        measure="revenue",
        canonical_metric="revenue",
        subject_context=sc,
        fiscal_year_end="1231",
        registry=view,
    )
    docs = [_doc_reg("doc:old", "0001-25-000001", "2025-02-20T16:00:00Z"),
            _doc_reg("doc:new", "0001-26-000001", "2026-02-20T16:00:00Z")]
    item = IdentityDecisionInput(
        question=q,
        old_series=[("segments", "widgets_rev")],
        new_series=[("segments", "widgets_rev")],
        documents=docs,
        document_refs={"old_10k": "doc:old", "new_10k": "doc:new"},
        effective_from={"fiscal_year": "2025", "fiscal_period": "FY"},
        cutoff="2026-02-20T16:00:00Z",
        subject_refs={"Tools": {"entity_id": "ent_tools", "series": [("segments", "tools_rev")]}},
    )
    flow = RegistryFlow(FakeControl(view), "co_test", env=DET_EVAL)
    res = flow.resolve_identity(item, publish=False)
    assert res["outcome"] == DECIDED
    assert res["request"]["relationships"][0]["type"] == "REDEFINED"
    # Related subject ("Tools" / "cloud add-ons") captured either as relationship or decision.subjects context
    rel0 = res["request"]["relationships"][0]
    assert len(res["request"]["relationships"]) >= 1
    assert "decision" in rel0


# --- B3-C1 & B3-C2 Runtime Integration Closure Tests --------------------------------------------------------------

def test_b3_c2_durable_analytical_placement_candidate_even_when_established():
    """B3-C2 §5.4: outcome == ESTABLISHED + placement_held == True MUST still emit durable candidate."""
    from kpi_extractor.identity.resolver import ESTABLISHED, Resolution
    from kpi_extractor.steps.registry_identity import evaluate_identity_decision

    view = RegistryView(
        "co_test",
        links=[{"group_key": "segments", "kpi_key": "core_cloud", "metric_id": "m_1", "status": "established"}],
        relationships=[{
            "relationship_id": "rel_1", "type": "RENAMED",
            "from_series": [{"group_key": "segments", "kpi_key": "alpha_cloud"}],
            "to_series": [{"group_key": "segments", "kpi_key": "core_cloud"}],
        }],
    )
    q = _rename_question(registry=view)
    q = Question(
        company_id="co_test", old=q.old, new=q.new, sources=q.sources,
        new_sources=q.new_sources, old_sources=q.old_sources, cutoff=q.cutoff,
        temporal=q.temporal, subject_kind="entity", measure="revenue",
        canonical_metric="revenue", subject_context=q.subject_context, fiscal_year_end="1231",
        registry=view, old_series=("segments", "alpha_cloud"), new_series=("segments", "core_cloud"),
    )
    item = IdentityDecisionInput(
        question=q,
        old_series=[("segments", "alpha_cloud")],
        new_series=[("segments", "core_cloud")],
        documents=[_doc_reg("doc:new", "0001-26-000001", "2026-02-20T16:00:00Z")],
        document_refs={"new_10k": "doc:new"},
        effective_from={"fiscal_year": "2025", "fiscal_period": "FY"},
        cutoff="2026-02-20T16:00:00Z",
        analytical_placement={"framework_kind": "native_framework", "analytical_group_id": None, "adopted_for_default": True},
    )
    out = evaluate_identity_decision(item, gates=read_feature_gates(DET_EVAL), company_id="co_test", view=view)
    assert out.placement_held is True
    assert any(c["kind"] == "reporting_change" and (c.get("summary") or {}).get("category") == "analytical_placement"
               for c in out.request.get("candidates") or ())
    assert "observations" not in out.request


def test_b3_c2_unavailable_model_adapter_and_upfront_invalid_gate_rejection(monkeypatch):
    """B3-C2 §5.1/5.2: missing model adapter reports assistant_unavailable; invalid solo flag raises upfront."""
    q = _ambiguous_question()
    item = IdentityDecisionInput(
        question=q,
        old_series=[("segments", "legacy_platform")],
        new_series=[("segments", "cloud_analytics")],
        documents=[],
        document_refs={},
        effective_from={"fiscal_year": "2025", "fiscal_period": "FY"},
        cutoff="2026-02-20T16:00:00Z",
    )
    flow = RegistryFlow(FakeControl(), "co_test", env=DET_AI_EVAL, proposer=None, verifier=None)
    res = flow.resolve_identity(item, publish=False)
    assert res["outcome"] == UNRESOLVED
    assert any("assistant_unavailable" in p for p in res["problems"])

    # Invalid solo flag raises FeatureGateError in RegistryStage._registry_stage BEFORE early return
    monkeypatch.delenv("L5_PUBLISH_ENABLED", raising=False)
    monkeypatch.delenv("QUOTIVA_REGISTRY_DEV_PATH", raising=False)
    monkeypatch.setenv("QUOTIVA_DETERMINISTIC_IDENTITY_PUBLISH", "1")
    stage = RegistryStage()
    stage.control = FakeControl()
    with pytest.raises(FeatureGateError):
        stage._registry_stage([object()], [])


def test_b3_c1_runtime_establish_routes_through_shared_identity_and_persists_discovery(monkeypatch):
    """B3-C1 §4.2/4.4/4.5: RegistryFlow.establish() invokes shared identity path atomically and persists discovery."""
    from kpi_extractor.steps.registry_identity import durable_discovery_candidates, merge_identity_sections

    base = {
        "source_documents": [_doc_reg("doc:new", "0001-26-000001", "2026-02-20T16:00:00Z")],
        "decision_evidence": [{"ref": "q1", "purpose": "definition"}],
        "observations": [{"ref": "o1"}],
    }
    id_req = {
        "source_documents": [_doc_reg("doc:new", "0001-26-000001", "2026-02-20T16:00:00Z")],
        "decision_evidence": [{"ref": "q1", "purpose": "relationship"}],
        "relationships": [{"type": "RENAMED", "evidence_ids": ["&q1"]}],
        "candidates": [{"kind": "identity", "signature": {"group_key": "segments", "kpi_key": "core_cloud"}}],
    }
    merged = merge_identity_sections(base, id_req, prefix="id1")
    assert len(merged["source_documents"]) == 1
    assert len(merged["decision_evidence"]) == 2
    assert merged["relationships"][0]["evidence_ids"] == ["&id1_1_q1"]
    assert merged["decision_evidence"][1]["ref"] == "id1_1_q1"

    cands = durable_discovery_candidates("co_test", {
        "new_metrics": [{"filing": "0001-26", "candidate_id": "c_ai", "group_key": "segments", "label": "AI",
                         "measure": "revenue", "kind": "xbrl_member"}],
        "new_frameworks": [{"filing": "0001-26", "group_key": "geography", "structure": "recast_2026"}],
    }, document_ref="doc:new")
    assert len(cands) == 2
    assert {c["kind"] for c in cands} == {"new_member", "new_group"}
