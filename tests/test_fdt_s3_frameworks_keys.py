"""FDT-S3 unit tests: entity hierarchy edges, analytical group constraints, framework parents,
multi-axis dimension validation, PublicationRequest S3 serialization, and RegistryView WP-A/S2/S3 helpers."""
from __future__ import annotations

import pytest

from kpi_extractor.ops.publication import PublicationBuildError, PublicationRequest
from kpi_extractor.registry.requests import (
    analytical_group_constraint,
    entity_hierarchy_edge,
    framework_parent,
    stable_uuid,
    validate_dimension_members,
    validate_s3_section_item,
)
from kpi_extractor.registry.view import RegistryView

ACC = "0000888888-26-000001"
TIME = "2026-11-10T16:00:00Z"
REL_UUID = stable_uuid("co_s3", "rel", "reclassified", "2026-Q1")
Q1_2025 = {"fiscal_year": "2025", "fiscal_period": "Q1"}
Q4_2025 = {"fiscal_year": "2025", "fiscal_period": "Q4"}
Q1_2026 = {"fiscal_year": "2026", "fiscal_period": "Q1"}
Q2_2026 = {"fiscal_year": "2026", "fiscal_period": "Q2"}


# --- 1. entity_hierarchy_edge -----------------------------------------------------------------------------------------

def test_entity_hierarchy_edge_normal_and_key_refs():
    edge = entity_hierarchy_edge(
        "co_s3", "ent_child", "ent_parent", "resolver:s3",
        effective_from=Q1_2025, known_from=TIME, known_from_precision="second", evidence_ids=["&q1"],
    )
    assert edge["child_entity_id"] == "ent_child"
    assert edge["parent_entity_id"] == "ent_parent"
    assert edge["edge_origin"] == "initial"
    assert edge["edge_id"] == entity_hierarchy_edge(
        "co_s3", "ent_child", "ent_parent", "resolver:s3",
        effective_from=Q1_2025, known_from=TIME, known_from_precision="second", evidence_ids=["&q1"],
    )["edge_id"]

    key_edge = entity_hierarchy_edge(
        "co_s3", "entk:child~12345678", "entk:parent~87654321", "resolver:s3",
        is_child_key=True, is_parent_key=True,
    )
    assert key_edge["child_entity_key"] == "entk:child~12345678"
    assert key_edge["parent_entity_key"] == "entk:parent~87654321"
    assert "child_entity_id" not in key_edge and "parent_entity_id" not in key_edge


def test_entity_hierarchy_edge_restructuring_and_reversal():
    restruct = entity_hierarchy_edge(
        "co_s3", "ent_child", "ent_new_parent", "owner:alice",
        edge_origin="restructuring", relationship_id=REL_UUID,
        effective_from=Q1_2026, known_from=TIME, known_from_precision="second", evidence_ids=["&q_rel"],
    )
    assert restruct["edge_origin"] == "restructuring"
    assert restruct["relationship_id"] == REL_UUID

    rev = entity_hierarchy_edge(
        "co_s3", "ent_child", None, "owner:alice",
        edge_origin=None, reverses=restruct["edge_id"],
        reversal_kind="quotiva_correction", reversal_reason="incorrect restructuring parent",
    )
    assert rev["reverses"] == restruct["edge_id"]
    assert rev["reversal_kind"] == "quotiva_correction"
    assert rev["edge_origin"] == "correction" and "parent_entity_id" not in rev


def test_entity_hierarchy_edge_refusals():
    with pytest.raises(ValueError, match="own parent"):
        entity_hierarchy_edge("co_s3", "ent_a", "ent_a", "resolver:s3")
    with pytest.raises(ValueError, match="relationship_id"):
        entity_hierarchy_edge("co_s3", "ent_c", "ent_p", "owner:alice", edge_origin="restructuring")
    with pytest.raises(ValueError, match="relationship_id"):
        entity_hierarchy_edge("co_s3", "ent_c", "ent_p", "owner:alice",
                              edge_origin="restructuring", relationship_id="not-a-uuid")
    with pytest.raises(ValueError, match="decided_by"):
        entity_hierarchy_edge("co_s3", "ent_c", "ent_p", "   ")
    with pytest.raises(ValueError, match="precision"):
        entity_hierarchy_edge("co_s3", "ent_c", "ent_p", "resolver:s3",
                              known_from=TIME, known_from_precision="unknown")
    with pytest.raises(ValueError, match="timezone"):
        entity_hierarchy_edge("co_s3", "ent_c", "ent_p", "resolver:s3",
                              known_from=TIME, known_from_precision="date")
    other = stable_uuid("co_s3", "other_edge")
    with pytest.raises(ValueError, match="both reverses and supersedes"):
        entity_hierarchy_edge("co_s3", "ent_c", "ent_p", "owner:alice",
                              reverses=other, supersedes_edge_id=other,
                              reversal_kind="quotiva_correction", reversal_reason="conflict")
    with pytest.raises(ValueError, match="reversal_reason"):
        entity_hierarchy_edge("co_s3", "ent_c", "ent_p", "owner:alice",
                              reverses=other, reversal_kind="quotiva_correction", reversal_reason="  ")
    with pytest.raises(ValueError, match="reversal_kind"):
        entity_hierarchy_edge("co_s3", "ent_c", "ent_p", "owner:alice",
                              reverses=other, reversal_kind="bad_kind", reversal_reason="why")


# --- 2. analytical_group_constraint -----------------------------------------------------------------------------------

def test_analytical_group_constraint_normal_mixed_container_and_reversal():
    normal = analytical_group_constraint(
        "co_s3", "ag_rev_geo", "revenue", "additive_breakdown", "resolver:s3",
        refinement_kind="knowledge_refinement", analytical_dimensions=["geography", "product"],
        taxonomy_version_id="fdt.v1.0.0", known_from=TIME, known_from_precision="second",
        classified_at=TIME, evidence_ids=["&q1"],
    )
    assert normal["family_constraint"] == "revenue"
    assert normal["additivity"] == "additive_breakdown"
    assert normal["analytical_dimensions"] == ["geography", "product"]
    assert normal["taxonomy_version"] == "fdt.v1.0.0"

    mixed = analytical_group_constraint(
        "co_s3", "ag_all_kpi", "mixed_container", "non_additive_breakdown", "resolver:s3",
        is_group_key=True,
    )
    assert mixed["analytical_group_key"] == "ag_all_kpi"
    assert mixed["family_constraint"] == "mixed_container"
    assert mixed["additivity"] == "non_additive_breakdown"

    rev = analytical_group_constraint(
        "co_s3", "ag_rev_geo", None, None, "owner:alice",
        refinement_kind=None, reverses=normal["constraint_id"],
        reversal_kind="quotiva_correction", reversal_reason="wrong additivity",
    )
    assert rev["reverses"] == normal["constraint_id"]
    for absent in ("family_constraint", "additivity", "refinement_kind"):
        assert absent not in rev

    rev_via_validate = validate_s3_section_item("analytical_group_constraint", {
        "company_id": "co_s3", "analytical_group_id": "ag_rev_geo",
        "decided_by": "owner:alice", "reverses": normal["constraint_id"],
        "reversal_kind": "quotiva_correction", "reversal_reason": "wrong additivity",
    })
    assert "family_constraint" not in rev_via_validate and "additivity" not in rev_via_validate
    assert "refinement_kind" not in rev_via_validate


def test_analytical_group_constraint_refusals():
    with pytest.raises(ValueError, match="mixed_container"):
        analytical_group_constraint("co_s3", "ag_1", "mixed_container", "additive_breakdown", "resolver:s3")
    with pytest.raises(ValueError, match="mixed_container"):
        analytical_group_constraint("co_s3", "ag_1", "mixed_container", "mixed_hierarchical", "resolver:s3")
    with pytest.raises(ValueError, match="duplicate"):
        analytical_group_constraint("co_s3", "ag_1", "revenue", "additive_breakdown", "resolver:s3",
                                    analytical_dimensions=["geography", "geography"])
    with pytest.raises(ValueError, match="invalid dimension slug"):
        analytical_group_constraint("co_s3", "ag_1", "revenue", "additive_breakdown", "resolver:s3",
                                    analytical_dimensions=["Bad-Slug"])
    with pytest.raises(ValueError, match="list or tuple"):
        analytical_group_constraint("co_s3", "ag_1", "revenue", "additive_breakdown", "resolver:s3",
                                    analytical_dimensions="geography")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="reversal must have family_constraint=None"):
        analytical_group_constraint("co_s3", "ag_1", "revenue", None, "owner:alice",
                                    reverses=stable_uuid("c1"), reversal_kind="quotiva_correction", reversal_reason="fix")


# --- 3. framework_parent ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("company,basis,metric,rel,scope", [
    ("co_asml", "basis:asml:net_sys_tech", "met_asml_net_system_sales", "complete_partition", "complete_parent"),
    ("co_blk", "basis:blk:base_fees", "met_blk_base_fees", "complete_partition", "complete_parent"),
    ("co_nke", "basis:nke:reg_prod", "met_nke_nike_brand_rev", "partial_subset", "partial_subset"),
    ("co_pld", "basis:pld:sc_fee", "met_pld_sc_fee_rev", "unconsolidated_subset", "partial_subset"),
    ("co_bax", "basis:bax:seg_2025", "met_bax_continuing_rev", "ex_corporate_unallocated", "ex_corporate"),
])
def test_framework_parent_metric_cases(company: str, basis: str, metric: str, rel: str, scope: str):
    rec = framework_parent(
        company, basis, "metric", rel, scope, "resolver:s3",
        parent_metric_ref=metric, parent_definition_ref=f"def:{metric}", parent_basis_ref=f"basis:{metric}",
        effective_from=Q1_2025, known_from=TIME, known_from_precision="second", evidence_ids=["&q_fp"],
    )
    assert rec["parent_kind"] == "metric"
    assert rec["parent_metric_id"] == metric
    assert rec["relationship_type"] == rel
    assert rec["completeness_scope"] == scope
    assert "parent_statement_anchor" not in rec


def test_framework_parent_statement_anchor_unresolved_and_reversal():
    anchor = {"statement": "income_statement", "line_key": "total_revenue", "scope": "consolidated"}
    sa = framework_parent(
        "co_s3", "basis:s3:seg", "statement_anchor", "complete_partition", "complete_parent",
        "resolver:s3", parent_statement_anchor=anchor,
    )
    assert sa["parent_statement_anchor"] == anchor
    assert "parent_metric_id" not in sa

    unres = framework_parent(
        "co_s3", "basis:s3:other", "unresolved", "supporting_detail", "unknown", "resolver:s3",
    )
    assert unres["parent_kind"] == "unresolved"
    assert "parent_metric_id" not in unres and "parent_statement_anchor" not in unres

    rev = framework_parent(
        "co_s3", "basis:s3:seg", None, None, None, "owner:alice",
        reverses=sa["record_id"], reversal_kind="quotiva_correction", reversal_reason="wrong statement line",
    )
    assert rev["reverses"] == sa["record_id"]
    for absent in ("parent_kind", "parent_metric_id", "parent_statement_anchor", "relationship_type", "completeness_scope"):
        assert absent not in rev


def test_framework_parent_xor_refusals():
    with pytest.raises(ValueError, match="parent_metric_ref"):
        framework_parent("co_s3", "b1", "metric", "complete_partition", "complete_parent", "resolver:s3")
    with pytest.raises(ValueError, match="parent_metric_ref"):
        framework_parent("co_s3", "b1", "unresolved", "supporting_detail", "unknown", "resolver:s3",
                         parent_metric_ref="met_1")
    with pytest.raises(ValueError, match="parent_statement_anchor"):
        framework_parent("co_s3", "b1", "statement_anchor", "complete_partition", "complete_parent", "resolver:s3")
    with pytest.raises(ValueError, match="parent_statement_anchor.scope"):
        framework_parent("co_s3", "b1", "statement_anchor", "complete_partition", "complete_parent", "resolver:s3",
                         parent_statement_anchor={"statement": "income_statement", "line_key": "rev"})
    with pytest.raises(ValueError, match="parent_definition_ref"):
        framework_parent("co_s3", "b1", "unresolved", "supporting_detail", "unknown", "resolver:s3",
                         parent_definition_ref="def:1")
    with pytest.raises(ValueError, match="reversal must have null"):
        framework_parent("co_s3", "b1", "metric", None, None, "owner:alice",
                         parent_metric_ref="met_1", reverses=stable_uuid("r1"),
                         reversal_kind="quotiva_correction", reversal_reason="fix")


# --- 4. validate_dimension_members ------------------------------------------------------------------------------------

def test_validate_dimension_members():
    assert validate_dimension_members({"geography": "north_america", "product": "footwear"}) == {
        "geography": "north_america", "product": "footwear",
    }
    for bad in ({}, {"Geography": "na"}, {"geography": "North America"}, "geography"):
        with pytest.raises(ValueError):
            validate_dimension_members(bad)  # type: ignore[arg-type]


# --- 5. PublicationRequest S3 sections, contract_version=3, allow_registry_only & idempotency -------------------------

def test_publication_request_s3_sections_version_and_signatures():
    edge = entity_hierarchy_edge("co_s3", "ent_c", "ent_p", "resolver:s3")
    con = analytical_group_constraint("co_s3", "ag_1", "revenue", "additive_breakdown", "resolver:s3")
    fp = framework_parent("co_s3", "basis:s3:rev", "metric", "complete_partition", "complete_parent",
                          "resolver:s3", parent_metric_ref="met_total_rev")

    r_all_1 = PublicationRequest(run_id="r1", job="s3", filing=ACC)
    assert r_all_1.add_entity_hierarchy_edge(edge) == edge["edge_id"]
    assert r_all_1.add_analytical_group_constraint(con) == con["constraint_id"]
    assert r_all_1.add_framework_parent(fp) == fp["record_id"]
    built_1 = r_all_1.build(allow_registry_only=True)

    r_all_2 = PublicationRequest(run_id="r1", job="s3", filing=ACC)
    r_all_2.add_framework_parent(fp)
    r_all_2.add_entity_hierarchy_edge(edge)
    r_all_2.add_analytical_group_constraint(con)
    built_2 = r_all_2.build(allow_registry_only=True)

    assert built_1["contract_version"] == 3
    assert built_1["operation_id"] == built_2["operation_id"]
    assert built_1["entity_hierarchy_edges"] == [edge]
    assert built_1["analytical_group_constraints"] == [con]
    assert built_1["framework_parents"] == [fp]

    # Distinct operation_id across distinct S3 sections.
    r_e = PublicationRequest(run_id="r1", job="s3", filing=ACC)
    r_e.add_entity_hierarchy_edge(edge)
    r_c = PublicationRequest(run_id="r1", job="s3", filing=ACC)
    r_c.add_analytical_group_constraint(con)
    r_f = PublicationRequest(run_id="r1", job="s3", filing=ACC)
    r_f.add_framework_parent(fp)
    op_ids = {r_e.build()["operation_id"], r_c.build()["operation_id"], r_f.build()["operation_id"]}
    assert len(op_ids) == 3

    # Empty request still refused even with allow_registry_only=True.
    with pytest.raises(PublicationBuildError):
        PublicationRequest(run_id="r1", job="s3", filing=ACC).build(allow_registry_only=True)


# --- 6. RegistryView WP-A / S2 / S3 retention & lookup helpers --------------------------------------------------------

def test_registry_view_retains_sections_and_lookup_helpers():
    e1 = entity_hierarchy_edge("co_s3", "ent_sub", "ent_old", "resolver:s3",
                               effective_from=Q1_2025, effective_to=Q4_2025)
    e1["feed_seq"] = 1
    e2 = entity_hierarchy_edge("co_s3", "ent_sub", "ent_new", "owner:alice",
                               edge_origin="restructuring", relationship_id=REL_UUID,
                               effective_from=Q1_2026)
    e2["feed_seq"] = 2
    e2_rev = entity_hierarchy_edge("co_s3", "ent_sub", None, "owner:alice",
                                   edge_origin=None, reverses=e2["edge_id"],
                                   reversal_kind="quotiva_correction", reversal_reason="reverted")
    e2_rev["feed_seq"] = 3

    c1 = analytical_group_constraint("co_s3", "ag_1", "unclassified", "non_additive_breakdown", "resolver:s3",
                                     effective_from=Q1_2025)
    c1["feed_seq"] = 1
    c2 = analytical_group_constraint("co_s3", "ag_1", "revenue", "additive_breakdown", "owner:alice",
                                     refinement_kind="knowledge_refinement", effective_from=Q1_2025,
                                     supersedes_constraint_id=c1["constraint_id"])
    c2["feed_seq"] = 2

    fp1 = framework_parent("co_s3", "basis:s3:rev", "metric", "partial_subset", "partial_subset",
                           "resolver:s3", parent_metric_ref="met_part", effective_from=Q1_2025)
    fp1["feed_seq"] = 1
    fp2 = framework_parent("co_s3", "basis:s3:rev", "metric", "complete_partition", "complete_parent",
                           "owner:alice", parent_metric_ref="met_full", effective_from=Q1_2026)
    fp2["feed_seq"] = 2

    view = RegistryView.of({
        "company_id": "co_s3",
        "entities": [
            {"entity_id": "ent_sub", "parent_entity_id": "ent_legacy_parent"},
            {"entity_id": "ent_fallback", "parent_entity_id": "ent_fb_parent"},
        ],
        "analytical_groups": [
            {"analytical_group_id": "ag_1", "measure_family": "revenue", "additivity": "additive_breakdown"},
            {"analytical_group_id": "ag_fb", "measure_family": "business_volume", "additivity": "non_additive_breakdown"},
        ],
        "entity_annotations": [{"annotation_id": "ann_1", "entity_id": "ent_sub", "entity_scope_code": "division"}],
        "entity_hierarchy_edges": [e1, e2, e2_rev],
        "analytical_group_constraints": [c1, c2],
        "framework_parents": [fp1, fp2],
        "classification_assertions": [{"assertion_id": "ca_1", "metric_id": "met_1"}],
    })

    # Retention checks.
    assert len(view.analytical_groups) == 2
    assert len(view.entity_annotations) == 1
    assert len(view.entity_hierarchy_edges) == 3
    assert len(view.analytical_group_constraints) == 2
    assert len(view.framework_parents) == 2
    assert len(view.classification_assertions) == 1

    # Lookup helpers & fallbacks.
    assert view.analytical_group("ag_fb")["additivity"] == "non_additive_breakdown"
    assert view.analytical_group("ag_missing") is None
    assert view.entity_parent_of("ent_sub", Q1_2025) == "ent_old"
    # e2 was reversed, so Q2_2026 has no live edge and falls back to entities.parent_entity_id.
    assert view.entity_parent_of("ent_sub", Q2_2026) == "ent_legacy_parent"
    assert view.entity_parent_of("ent_fallback") == "ent_fb_parent"
    assert view.entity_parent_of("ent_missing") is None

    assert view.group_constraint_of("ag_1", Q1_2025)["constraint_id"] == c2["constraint_id"]
    assert view.group_constraint_of("ag_fb")["analytical_group_id"] == "ag_fb"
    assert view.group_constraint_of("ag_missing") is None

    assert view.framework_parent_of("basis:s3:rev", Q1_2025)["parent_metric_id"] == "met_part"
    assert view.framework_parent_of("basis:s3:rev", Q2_2026)["parent_metric_id"] == "met_full"
    assert view.framework_parent_of("basis:s3:missing") is None

    # Backward compatibility when company_view omits new fields.
    legacy = RegistryView.of({"company_id": "co_old"})
    assert legacy.analytical_groups == []
    assert legacy.entity_annotations == []
    assert legacy.entity_hierarchy_edges == []
    assert legacy.analytical_group_constraints == []
    assert legacy.framework_parents == []
    assert legacy.classification_assertions == []


def test_fdt_s3_review_regressions_direct_import_reversals_uuids_and_view_order():
    import subprocess, sys
    # Direct fresh-process import of fdt_s3_requests must not raise circular ImportError.
    proc = subprocess.run([sys.executable, "-c", "import kpi_extractor.registry.fdt_s3_requests"], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr

    # Reversal CHECK parity: non-empty dimensions on constraint reversal & non-null relationship/scope on parent reversal rejected.
    c1 = analytical_group_constraint("co_s3", "ag_1", "revenue", "additive_breakdown", "owner:alice")
    with pytest.raises(ValueError, match="empty analytical_dimensions"):
        analytical_group_constraint("co_s3", "ag_1", None, None, "owner:alice",
                                    analytical_dimensions=["geo"], reverses=c1["constraint_id"],
                                    reversal_kind="quotiva_correction", reversal_reason="bad")
    fp1 = framework_parent("co_s3", "basis:1", "unresolved", "partial_subset", "unknown", "owner:alice")
    with pytest.raises(ValueError, match="relationship_type"):
        framework_parent("co_s3", "basis:1", None, "complete_partition", "complete_parent", "owner:alice",
                         reverses=fp1["record_id"], reversal_kind="quotiva_correction", reversal_reason="bad")

    # Non-UUID IDs rejected.
    with pytest.raises(ValueError, match="UUID"):
        entity_hierarchy_edge("co_s3", "ent_a", "ent_b", "owner:alice", edge_id="not-a-uuid")
    with pytest.raises(ValueError, match="UUID"):
        analytical_group_constraint("co_s3", "ag_1", "revenue", "additive_breakdown", "owner:alice", constraint_id="bad")
    with pytest.raises(ValueError, match="UUID"):
        framework_parent("co_s3", "basis:1", "unresolved", "partial_subset", "unknown", "owner:alice", record_id="bad")

    # Explicit None ID alongside *_key in validate_s3_section_item works cleanly.
    validated = validate_s3_section_item("framework_parent", {
        "company_id": "co_s3", "basis_ref": "basis:1", "parent_kind": "metric",
        "parent_metric_id": None, "parent_metric_key": "metk:rev",
        "relationship_type": "complete_partition", "completeness_scope": "complete_parent",
        "decided_by": "owner:alice",
    })
    assert validated["parent_metric_key"] == "metk:rev"

    # RegistryView._latest_live: reversed superseder does NOT retire original; ties without seq pick latest entry.
    c_a = {"constraint_id": "c_a", "analytical_group_id": "ag_x", "family_constraint": "revenue"}
    c_b = {"constraint_id": "c_b", "analytical_group_id": "ag_x", "family_constraint": "profitability", "supersedes_constraint_id": "c_a"}
    c_b_rev = {"constraint_id": "c_b_rev", "analytical_group_id": "ag_x", "reverses": "c_b"}
    view_rev = RegistryView.of({"company_id": "co_s3", "analytical_group_constraints": [c_a, c_b, c_b_rev]})
    assert view_rev.group_constraint_of("ag_x")["constraint_id"] == "c_a"

    e_old = {"edge_id": "e1", "child_entity_id": "ent_c", "parent_entity_id": "p_2025", "effective_from": Q1_2025, "effective_to": Q4_2025}
    e_new = {"edge_id": "e2", "child_entity_id": "ent_c", "parent_entity_id": "p_2026", "effective_from": Q1_2026}
    view_noseq = RegistryView.of({"company_id": "co_s3", "entity_hierarchy_edges": [e_old, e_new]})
    assert view_noseq.entity_parent_of("ent_c") == "p_2026"
