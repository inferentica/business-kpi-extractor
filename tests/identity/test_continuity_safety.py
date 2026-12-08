"""Phase 4 Batch 1 (P4-03): Deterministic continuity safety, OD-1 RENAMED policy, conflict-first resolution,
measure-aware BASIS/UNCHANGED handling, and subject-aware classification. Every document here is SYNTHETIC."""
from __future__ import annotations

from kpi_extractor.identity.contracts import SubjectContext
from kpi_extractor.identity.resolver import CONFLICTING, DECIDED, ESTABLISHED, PROPOSED, UNRESOLVED, Question, resolve
from kpi_extractor.identity.statements import Line
from kpi_extractor.identity.subjects import DESTINATION, MOVED, SOURCE, parse_move
from kpi_extractor.registry.view import RegistryView
from tests.identity.conftest import synthetic
from tests.identity.test_resolver import pair, question


# 1. Positive SAME cases
def test_category_1_positive_same_cases():
    old = synthetic("old", "The Widgets segment includes our widget hardware and subscriptions.")
    same = synthetic("new", "The Widgets segment remains unchanged.",
                     "The Widgets segment includes our widget hardware and subscriptions.")
    out = resolve(question("Widgets", "Widgets", old, same, overlaps=[pair("1,000", "1,000")]))
    assert (out.outcome, out.type, out.decided_by) == (DECIDED, "SAME", "resolver:p3-1")

    # Comprehensive continuity (composition + historical results) decides SAME for metric;
    # composition-only continuity decides SAME for entity but holds for metric (C5).
    comprehensive = synthetic("new", "There were no changes to the composition or historical results of the Widgets segment.")
    out_comp = resolve(question("Widgets", "Widgets", old, comprehensive, measure="operating_income"))
    assert (out_comp.outcome, out_comp.type) == (DECIDED, "SAME")

    equiv = synthetic("new", "There were no changes to the composition of the Widgets segment.")
    out_entity = resolve(question("Widgets", "Widgets", old, equiv, subject_kind="entity", measure=None))
    assert (out_entity.outcome, out_entity.type) == (DECIDED, "SAME")
    out_metric_partial = resolve(question("Widgets", "Widgets", old, equiv, measure="operating_income", subject_kind="metric"))
    assert out_metric_partial.outcome == UNRESOLVED and any("composition-only" in q for q in out_metric_partial.questions)

    corrected = synthetic("new", "Widgets revenue for prior periods was restated to correct an error in revenue timing.")
    out_corr = resolve(question("Widgets", "Widgets", old, corrected, overlaps=[pair("1,000", "1,500")]))
    assert (out_corr.outcome, out_corr.type) == (DECIDED, "SAME")


# 2. Positive RENAMED cases (equivalent continuity wording without "unchanged", AND identical old/new definitions)
def test_category_2_positive_renamed_with_equivalent_continuity_and_identical_definitions():
    old = synthetic("old", "The Widgets segment includes widget hardware and cloud subscriptions.")
    for phrasing in (
        "The Company renamed Widgets to Devices, with no changes to the composition of the segment.",
        "We renamed Widgets to Devices; the Devices segment reflects the same business activities.",
        "The segment formerly known as Widgets was renamed to Devices with identical scope.",
        "Widgets was renamed to Devices, representing a name change only.",
    ):
        new = synthetic("new", phrasing)
        out = resolve(question("Widgets", "Devices", old, new, overlaps=[pair("500", "500")]))
        assert (out.outcome, out.type, out.decided_by) == (DECIDED, "RENAMED", "resolver:p3-1")

    # Separate continuity sentence naming only the new line alongside a bare rename
    new_sep = synthetic("new", "The Company renamed Widgets to Devices.",
                        "The Devices segment comprises the same business activities as the prior period.")
    out_sep = resolve(question("Widgets", "Devices", old, new_sep))
    assert (out_sep.outcome, out_sep.type) == (DECIDED, "RENAMED")

    # Verbatim/normalized identical old and new definitions from old and new sources (no continuity keyword at all)
    new_defs = synthetic("new", "The Company renamed the segment formerly known as Widgets to Devices.",
                         "The Devices segment includes widget hardware and cloud subscriptions.")
    out_defs = resolve(question("Widgets", "Devices", old, new_defs))
    assert (out_defs.outcome, out_defs.type) == (DECIDED, "RENAMED")
    assert {p for p, _ in out_defs.quotes} >= {"relationship", "old_definition", "new_definition"}


# 3. Bare rename with insufficient continuity evidence -> held (PROPOSED / UNCERTAIN, NOT DECIDED)
def test_category_3_bare_rename_is_held_never_decided():
    old = synthetic("old", "The Widgets segment includes widget hardware and repair services.")
    # No definitions in new and no continuity wording
    bare = synthetic("new", "The Company renamed the segment formerly known as Widgets to Devices.")
    out = resolve(question("Widgets", "Devices", old, bare, overlaps=[pair("500", "500")]))
    assert (out.outcome, out.type, out.proposed, out.decided_by) == (PROPOSED, "UNCERTAIN", "RENAMED", None)
    assert any("continuity" in m for m in out.missing)

    # Differing definitions in old vs new beside a bare rename -> still NOT decided
    shrunk = synthetic("new", "The Company renamed the segment formerly known as Widgets to Devices.",
                       "The Devices segment includes widget hardware.")
    out_diff = resolve(question("Widgets", "Devices", old, shrunk))
    assert (out_diff.outcome, out_diff.type, out_diff.proposed, out_diff.decided_by) == (
        PROPOSED, "UNCERTAIN", "RENAMED", None)


# 4. Rename combined with scope change -> blocked / REDEFINED, never RENAMED (H4-d53e2915e8#4 class)
def test_category_4_rename_with_scope_change_never_renamed():
    old = synthetic("old", "The Widgets segment includes widget hardware.")
    # Explicit rename + scope transfer -> REDEFINED
    new = synthetic("new", "The Company renamed the Widgets segment to Devices.",
                    "In the first quarter, we moved the Gadgets business from Tools into Devices.",
                    "The Devices segment includes widget hardware and gadgets.")
    out = resolve(question("Widgets", "Devices", old, new))
    assert (out.outcome, out.type) == (DECIDED, "REDEFINED")
    assert any(a["type"] == "RENAMED" for a in out.also)

    # Rename claiming unchanged composition alongside a scope change -> CONFLICTING, never RENAMED
    contradicted = synthetic("new", "We renamed Widgets to Devices; name change only.",
                             "Beginning this quarter, Devices now includes our cloud hosting business, previously "
                             "reported in Services.")
    out_c = resolve(question("Widgets", "Devices", old, contradicted))
    assert out_c.outcome == CONFLICTING and out_c.type == "UNCERTAIN"

    # Rename beside wider _CHANGED wording ("folded into") -> blocked as CONFLICTING
    folded = synthetic("new", "We renamed Widgets to Devices, with no changes to the composition.",
                       "The Gadgets business was folded into Devices.")
    out_f = resolve(question("Widgets", "Devices", old, folded))
    assert out_f.outcome == CONFLICTING and out_f.type == "UNCERTAIN"


# 5. Basis change combined with continuity wording (H4-1eef375355#3 class)
def test_category_5_basis_change_beside_continuity_wording_never_same():
    old = synthetic("old", "Widgets segment operating income is defined as GAAP operating income before corporate taxes.")
    # Breakdown-wide CODM/profit-measure basis change alongside "no impact on revenues" and line unchanged
    new_group = synthetic(
        "new",
        "Effective this quarter, our CODM changed the measure of segment profit to Adjusted EBITDA, which now "
        "excludes stock-based compensation and corporate overhead, with no impact on segment revenues.",
        "The Widgets segment remains unchanged.",
    )
    out_op = resolve(question("Widgets", "Widgets", old, new_group, measure="operating_income"))
    assert out_op.outcome == CONFLICTING and out_op.type == "UNCERTAIN" and out_op.proposed == "BASIS_CHANGE"

    # Line-specific profit-measure basis change in the same sentence as "no impact on revenues" -> BASIS_CHANGE
    new_line = synthetic(
        "new",
        "Effective Q1, Widgets segment Adjusted EBITDA now excludes shared services and corporate overhead, with no "
        "impact on Widgets revenues.",
        "Widgets segment Adjusted EBITDA is defined as segment operating income excluding depreciation and shared services.",
    )
    out_line = resolve(question("Widgets", "Widgets", old, new_line, measure="operating_income"))
    assert (out_line.outcome, out_line.type) == (DECIDED, "BASIS_CHANGE")

    # Unattributed revision (without CORRECTION) beside unchanged -> CONFLICTING, never SAME
    new_rev = synthetic("new", "The Widgets segment remains unchanged.",
                        "Widgets revenue for prior periods was revised.")
    out_rev = resolve(question("Widgets", "Widgets", old, new_rev, measure="revenue"))
    assert out_rev.outcome == CONFLICTING and out_rev.type == "UNCERTAIN"


# 6. Cross-measure contradictions (revenue unchanged != operating_income unchanged)
def test_category_6_cross_measure_contradictions():
    old = synthetic("old", "Widgets segment operating income is defined as regional operating profit.")
    rev_only = synthetic("new", "Widgets revenues remain unchanged.")
    out_op = resolve(question("Widgets", "Widgets", old, rev_only, measure="operating_income"))
    assert out_op.outcome == UNRESOLVED and out_op.type == "UNCERTAIN"
    assert any("another measure" in q and "operating_income" in q for q in out_op.questions)

    # Same sentence DOES decide SAME when measure is revenue
    out_rev = resolve(question("Widgets", "Widgets", old, rev_only, measure="revenue"))
    assert (out_rev.outcome, out_rev.type) == (DECIDED, "SAME")

    # Revenue-only unchanged does not conflict with an operating_income basis change
    op_basis = synthetic(
        "new",
        "Widgets segment operating income now excludes corporate overhead and stock-based compensation.",
        "Widgets revenues remain unchanged.",
        "Widgets segment operating income is defined as segment profit before corporate overhead.",
    )
    out_op_basis = resolve(question("Widgets", "Widgets", old, op_basis, measure="operating_income"))
    assert (out_op_basis.outcome, out_op_basis.type) == (DECIDED, "BASIS_CHANGE")


# 7. Entity-level reclassification (subject_kind="entity" -> RECLASSIFIED, never REDEFINED; BASIS_CHANGE blocked)
def test_category_7_entity_level_reclassification_and_basis_block():
    old = synthetic("old", "Gadgets includes consumer gadget products.")
    # Two-sided move using "reclassified"
    reclass_doc = synthetic("new", "In Q1, we reclassified our Gadgets business from Tools into Widgets.",
                            "Gadgets includes consumer gadget products.")
    out = resolve(question("Gadgets", "Gadgets", old, reclass_doc, subject_kind="entity"))
    assert (out.outcome, out.type) == (DECIDED, "RECLASSIFIED")

    # Precedence: tie between SCOPE ("realigned") and MEMBERSHIP ("reclassified") for entity -> RECLASSIFIED
    tie_doc = synthetic("new", "Gadgets was realigned this year.", "Gadgets was reclassified under Widgets.",
                        "Gadgets includes consumer gadget products.")
    out_tie = resolve(question("Gadgets", "Gadgets", old, tie_doc,
                               subject_context=SubjectContext(subject_kind="entity")))
    assert (out_tie.outcome, out_tie.type) == (DECIDED, "RECLASSIFIED")

    # Single-sided move and past-tense reporting in subjects.py
    m_past = parse_move("Gadgets was reported in the Tools segment.")
    assert m_past is not None and m_past.destination == "Tools segment" and m_past.role(Line.of("Gadgets")) == MOVED
    m_now = parse_move("Gadgets is now reported in the Widgets segment.")
    assert m_now is not None and m_now.destination == "Widgets segment" and m_now.role(Line.of("Widgets")) == DESTINATION
    m_src = parse_move("Gadgets was previously reported in the Tools segment.")
    assert m_src is not None and m_src.source == "Tools segment" and m_src.role(Line.of("Tools")) == SOURCE
    m_reclass = parse_move("We reclassified our Gadgets unit from Tools to Widgets.")
    assert m_reclass is not None and m_reclass.source == "Tools" and m_reclass.destination == "Widgets"

    out_single = resolve(question("Gadgets", "Gadgets", old,
                                    synthetic("new", "Gadgets is now reported in the Widgets segment.",
                                              "Gadgets includes consumer gadget products."),
                                    subject_kind="entity"))
    assert (out_single.outcome, out_single.type) == (DECIDED, "RECLASSIFIED")

    # Entity-level BASIS_CHANGE is blocked
    basis_doc = synthetic("new", "Effective Q1, Gadgets Adjusted EBITDA now excludes corporate overhead.",
                          "Gadgets includes consumer gadget products.")
    out_basis = resolve(question("Gadgets", "Gadgets", old, basis_doc, subject_kind="entity"))
    assert out_basis.outcome == UNRESOLVED and out_basis.type == "UNCERTAIN"


# 8. Metric-level redefinition (subject_kind="metric" -> REDEFINED, never RECLASSIFIED; entity move != continuity)
def test_category_8_metric_level_redefinition():
    old = synthetic("old", "The Widgets segment includes widget hardware.")
    new = synthetic("new", "In Q1, we reclassified our Gadgets business from Tools into Widgets.",
                    "The Widgets segment includes widget hardware and consumer gadgets.")
    out_dest = resolve(question("Widgets", "Widgets", old, new, subject_kind="metric", measure="revenue"))
    assert (out_dest.outcome, out_dest.type) == (DECIDED, "REDEFINED")

    old_tools = synthetic("old", "The Tools segment includes tools and consumer gadgets.")
    new_tools = synthetic("new", "In Q1, we reclassified our Gadgets business from Tools into Widgets.",
                          "The Tools segment includes industrial tools.")
    out_src = resolve(question("Tools", "Tools", old_tools, new_tools,
                               subject_context=SubjectContext(subject_kind="metric", measure_family="revenue")))
    assert (out_src.outcome, out_src.type) == (DECIDED, "REDEFINED")

    # A move of the entity alone does not change or establish continuity for a different measure of the moved entity
    out_moved_metric = resolve(question(
        "Gadgets", "Gadgets",
        synthetic("old", "Gadgets includes consumer gadgets."),
        synthetic("new", "We moved Gadgets from Tools into Widgets.", "Gadgets revenues remain unchanged."),
        subject_kind="metric", measure="operating_income",
    ))
    assert out_moved_metric.outcome == UNRESOLVED and out_moved_metric.type == "UNCERTAIN"


# 9. Genuine contradictory disclosures -> CONFLICTING (including unlinked asymmetry)
def test_category_9_genuine_contradictory_disclosures():
    old = synthetic("old", "The Widgets segment includes widget hardware.")
    both = synthetic("new", "We realigned the Widgets segment to include cloud services.",
                     "The Widgets segment remains unchanged.")
    out = resolve(question("Widgets", "Widgets", old, both))
    assert out.outcome == CONFLICTING and out.type == "UNCERTAIN"

    # Unlinked asymmetry fix: "Widgets is unchanged" + "Devices was realigned" must never decide SAME
    unlinked = synthetic("new", "The Widgets segment remains unchanged.",
                         "The Devices segment was realigned to include cloud services.")
    out_unlinked = resolve(question("Widgets", "Devices", old, unlinked))
    assert out_unlinked.outcome == UNRESOLVED and out_unlinked.type == "UNCERTAIN"

    # Same-side unlinked contradiction ("Widgets is unchanged" + "Widgets was realigned", new="Devices") -> CONFLICTING
    same_side = synthetic("new", "The Widgets segment remains unchanged.",
                          "The Widgets segment was realigned to include cloud services.")
    out_same_side = resolve(question("Widgets", "Devices", old, same_side))
    assert out_same_side.outcome == CONFLICTING and out_same_side.type == "UNCERTAIN"


# 10. Insufficient-evidence outcomes -> UNRESOLVED / UNCERTAIN
def test_category_10_insufficient_evidence_and_period_certainty():
    old = synthetic("old", "The Widgets segment includes widget hardware.")
    silent = synthetic("new", "Widgets revenue grew 10% year over year.")
    out = resolve(question("Widgets", "Widgets", old, silent, overlaps=[pair("1,000", "1,000")]))
    assert (out.outcome, out.type) == (UNRESOLVED, "UNCERTAIN")

    # RegistryView.certainty receives question.period so period-specific UNCERTAIN is respected
    view = RegistryView(
        "co_fixture",
        entities=[{"entity_id": "e1"}],
        metrics=[{"metric_id": "m1", "entity_id": "e1", "measure": "revenue"}],
        links=[{"group_key": "seg", "kpi_key": "widgets", "metric_id": "m1", "status": "established"}],
        mappings=[{"mapping_id": "map1", "metric_id": "m1", "group_key": "seg", "kpi_key": "widgets",
                   "definition_ref": "d1", "basis_ref": "b1", "state": "active"}],
        relationships=[
            {"relationship_id": "r1", "type": "SAME",
             "from_series": [{"group_key": "seg", "kpi_key": "widgets"}],
             "to_series": [{"group_key": "seg", "kpi_key": "widgets"}],
             "effective_from": {"fiscal_year": "2025", "fiscal_period": "Q1"},
             "effective_to": {"fiscal_year": "2025", "fiscal_period": "Q3"},
             "feed_seq": 1, "seq": 1},
            {"relationship_id": "r2", "type": "UNCERTAIN",
             "from_series": [{"group_key": "seg", "kpi_key": "widgets"}],
             "to_series": [{"group_key": "seg", "kpi_key": "widgets"}],
             "effective_from": {"fiscal_year": "2026", "fiscal_period": "Q1"},
             "feed_seq": 2, "seq": 1},
        ],
    )
    assert resolve(question("Widgets", "Widgets", old, silent, registry=view, new_series=("seg", "widgets"),
                            period={"fiscal_year": "2025", "fiscal_period": "Q2"})).outcome == ESTABLISHED
    assert resolve(question("Widgets", "Widgets", old, silent, registry=view, new_series=("seg", "widgets"),
                            period={"fiscal_year": "2026", "fiscal_period": "Q1"})).outcome == UNRESOLVED


# 11. Non-continuity structural decisions decide cleanly when definitions are present (no collapse into CONFLICTING)
def test_category_11_structural_decisions_remain_clean():
    # BASIS_CHANGE
    out_basis = resolve(question(
        "Widgets", "Widgets",
        synthetic("old", "Widgets operating profit includes stock-based compensation."),
        synthetic("new", "Effective Q1, Widgets segment profit measure changed to Adjusted EBITDA, which now excludes "
                         "stock-based compensation.",
                  "Widgets segment profit is defined as operating income before depreciation and stock-based compensation."),
        measure="operating_income",
    ))
    assert (out_basis.outcome, out_basis.type) == (DECIDED, "BASIS_CHANGE")

    # REDEFINED
    out_redef = resolve(question(
        "Widgets", "Widgets",
        synthetic("old", "The Widgets segment includes widget hardware."),
        synthetic("new", "We moved Gadgets from Tools into Widgets and prior periods were recast.",
                  "The Widgets segment includes widget hardware and gadgets."),
    ))
    assert (out_redef.outcome, out_redef.type) == (DECIDED, "REDEFINED")

    # RECLASSIFIED
    out_reclass = resolve(question(
        "Widgets (reportable)", "Widgets (other)",
        synthetic("old", "Widgets includes widget hardware."),
        synthetic("new", "Widgets is no longer considered a reportable segment.", "Widgets includes widget hardware."),
    ))
    assert (out_reclass.outcome, out_reclass.type) == (DECIDED, "RECLASSIFIED")

    # SPLIT
    out_split = resolve(question(
        "Widgets", "Hardware / Software",
        synthetic("old", "The Widgets segment includes hardware and software."),
        synthetic("new", "The Widgets segment was split into Hardware and Software.",
                  "The Hardware segment includes widget devices."),
    ))
    assert (out_split.outcome, out_split.type) == (DECIDED, "SPLIT")

    # MERGED
    out_merged = resolve(question(
        "Hardware / Software", "Widgets",
        synthetic("old", "The Hardware segment includes widget devices."),
        synthetic("new", "During Q1, the Hardware and Software segments were combined into a new segment called Widgets.",
                  "The Widgets segment includes hardware and software."),
    ))
    assert (out_merged.outcome, out_merged.type) == (DECIDED, "MERGED")


# C2 §5.3: Established registry link must check eligible current-filing disclosures for contradictions
def test_c2_registry_established_link_blocked_by_eligible_current_contradiction():
    view = RegistryView(
        "co_fixture",
        entities=[{"entity_id": "e1"}],
        metrics=[{"metric_id": "m1", "entity_id": "e1", "measure": "revenue"}],
        links=[{"group_key": "seg", "kpi_key": "widgets", "metric_id": "m1", "status": "established"}],
        mappings=[{"mapping_id": "map1", "metric_id": "m1", "group_key": "seg", "kpi_key": "widgets",
                   "definition_ref": "d1", "basis_ref": "b1", "state": "active"}],
        relationships=[],
    )
    old = synthetic("old", "The Widgets segment includes widget hardware.")
    old.disclosed_at = "2025-02-01"
    contra = synthetic("new", "Effective Q1 2025, Widgets was redefined to include the Gadgets business.")
    contra.disclosed_at = "2025-05-01"

    q_contradicted = question("Widgets", "Widgets", old, contra, registry=view, new_series=("seg", "widgets"),
                              period={"fiscal_year": "2025", "fiscal_period": "Q1"}, cutoff="2025-06-30")
    out_contra = resolve(q_contradicted)
    assert out_contra.outcome == CONFLICTING and out_contra.method == "registry" and out_contra.conflicting

    # Post-cutoff contradictory filing is excluded, so the established registry link still holds as-of the earlier cutoff.
    q_before = question("Widgets", "Widgets", old, contra, registry=view, new_series=("seg", "widgets"),
                        period={"fiscal_year": "2025", "fiscal_period": "Q1"}, cutoff="2025-04-15")
    assert resolve(q_before).outcome == ESTABLISHED


# C5: Composition-only vs complete metric continuity, identical definitions vs basis change, and competing structural changes
def test_c5_partial_continuity_identical_defs_vs_basis_and_competing_structural_changes():
    old = synthetic("old", "The Widgets segment includes widget hardware.")
    # Rename + composition-only sentence -> holds (PROPOSED) on metric question, never DECIDED RENAMED.
    partial_rename = synthetic("new", "We renamed Widgets to Devices.",
                               "The composition of the Devices segment remained unchanged.")
    out_partial = resolve(question("Widgets", "Devices", old, partial_rename, measure="operating_income", subject_kind="metric"))
    assert out_partial.outcome == PROPOSED and out_partial.type == "UNCERTAIN"

    # Rename + verbatim identical definitions + co-occurring basis change -> must NOT decide RENAMED.
    basis_clash = synthetic("new", "We renamed Widgets to Devices.",
                            "The Devices segment includes widget hardware.",
                            "Effective Q1 2025, Devices segment profit measure changed to Adjusted EBITDA excluding stock-based compensation.")
    out_basis = resolve(question("Widgets", "Devices", old, basis_clash, measure="operating_income", subject_kind="metric"))
    assert out_basis.type != "RENAMED"

    # Competing structural changes (REDEFINED + BASIS_CHANGE) on the same subject/period -> CONFLICTING, neither silently dropped.
    competing = synthetic(
        "new",
        "We realigned the Widgets segment to include cloud services.",
        "We also changed the Widgets segment profit measure to Adjusted EBITDA excluding stock-based compensation.",
        "The Widgets segment includes widget hardware and cloud services.",
    )
    out_competing = resolve(question("Widgets", "Widgets", old, competing, measure="operating_income", subject_kind="metric"))
    assert out_competing.outcome == CONFLICTING and out_competing.type == "UNCERTAIN"
    also_types = {item["type"] for item in out_competing.also}
    assert {"REDEFINED", "BASIS_CHANGE"} <= also_types


# F4: Canonical target_period_of in _registry() and cross_measure_hold()
def test_f4_registry_resolution_uses_canonical_target_period():
    from kpi_extractor.identity.contracts import TemporalContext, TimestampValue, fiscal_window_for

    view = RegistryView(
        "co_fixture",
        entities=[{"entity_id": "e1"}],
        metrics=[{"metric_id": "m1", "entity_id": "e1", "measure": "revenue"}],
        links=[{"group_key": "seg", "kpi_key": "widgets", "metric_id": "m1", "status": "established",
                "effective_from": {"fiscal_year": "2025", "fiscal_period": "Q1"},
                "effective_to": {"fiscal_year": "2025", "fiscal_period": "Q3"}}],
        mappings=[{"mapping_id": "map1", "metric_id": "m1", "group_key": "seg", "kpi_key": "widgets",
                   "definition_ref": "d1", "basis_ref": "b1", "state": "active",
                   "effective_from": {"fiscal_year": "2025", "fiscal_period": "Q1"},
                   "effective_to": {"fiscal_year": "2025", "fiscal_period": "Q3"}}],
        relationships=[
            {"relationship_id": "r1", "type": "SAME",
             "from_series": [{"group_key": "seg", "kpi_key": "widgets"}],
             "to_series": [{"group_key": "seg", "kpi_key": "widgets"}],
             "effective_from": {"fiscal_year": "2025", "fiscal_period": "Q1"},
             "effective_to": {"fiscal_year": "2025", "fiscal_period": "Q3"},
             "feed_seq": 1, "seq": 1},
        ],
    )
    old = synthetic("old", "The Widgets segment includes widget hardware.")
    old.disclosed_at = "2025-02-01"
    silent = synthetic("new", "Widgets revenue grew 5%.")
    silent.disclosed_at = "2025-05-01"

    # 1. Explicit Phase 4 TemporalContext.target_period WITHOUT legacy Question.period -> resolves cleanly.
    tc_in = TemporalContext(target_period=fiscal_window_for("FY2025-Q2"),
                            observation_period=fiscal_window_for("FY2024-Q2"),
                            cutoff=TimestampValue.parse("2025-06-30"))
    q_in = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": old, "new": silent},
                    ("new",), ("old",), registry=view, new_series=("seg", "widgets"), temporal=tc_in)
    assert resolve(q_in, strict=True).outcome == ESTABLISHED

    # 2. Registry link/relationship OUTSIDE effective window via target_period -> NOT established.
    tc_out = TemporalContext(target_period=fiscal_window_for("FY2025-Q4"),
                             observation_period=fiscal_window_for("FY2025-Q2"),
                             cutoff=TimestampValue.parse("2026-02-15"))
    q_out = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": old, "new": silent},
                     ("new",), ("old",), registry=view, new_series=("seg", "widgets"), temporal=tc_out)
    assert resolve(q_out, strict=True).outcome == UNRESOLVED

    # 3. observation_period only (missing target_period) -> must NOT trigger unrestricted registry lookup.
    tc_obs_only = TemporalContext(observation_period=fiscal_window_for("FY2025-Q2"),
                                  cutoff=TimestampValue.parse("2025-06-30"))
    q_obs_only = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": old, "new": silent},
                          ("new",), ("old",), registry=view, new_series=("seg", "widgets"), temporal=tc_obs_only)
    assert resolve(q_obs_only).outcome == UNRESOLVED

    # 4. Conflicting target_period vs legacy period -> fails closed (CONFLICTING / UNRESOLVED).
    q_conflict = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": old, "new": silent},
                          ("new",), ("old",), registry=view, new_series=("seg", "widgets"),
                          temporal=tc_in, period={"fiscal_year": "2025", "fiscal_period": "Q1"})
    assert resolve(q_conflict).outcome == CONFLICTING

    # 5. Established registry link via TemporalContext.target_period + eligible current contradiction -> CONFLICTING.
    contra = synthetic("new", "Effective Q2 2025, Widgets was redefined to include the Gadgets business.")
    contra.disclosed_at = "2025-05-01"
    q_contra = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": old, "new": contra},
                        ("new",), ("old",), registry=view, new_series=("seg", "widgets"), temporal=tc_in)
    assert resolve(q_contra, strict=True).outcome == CONFLICTING
