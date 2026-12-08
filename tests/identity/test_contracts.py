"""Unit and contract tests for Phase 4 shared temporal, subject, and measure contracts (`P4-01`, C1/C3/C4)."""
from __future__ import annotations

from datetime import date, timezone

import pytest

from kpi_extractor.identity.contracts import (
    CANONICAL_PROFIT_METRICS,
    ELIGIBLE,
    INELIGIBLE,
    MEASURE_FAMILIES,
    MEASURES,
    SUBJECT_KINDS,
    UNKNOWN,
    SubjectContext,
    TemporalContext,
    TimestampValue,
    disclosure_eligibility,
    fiscal_period_of_date,
    fiscal_window_for,
    is_after_cutoff,
    measure_family_compatible,
    measures_economically_compatible,
)
from kpi_extractor.identity.passages import SourceText
from kpi_extractor.identity.proposals import _wrong_measure
from kpi_extractor.identity.resolver import Question
from kpi_extractor.identity.statements import Line
from kpi_extractor.identity.validation import CONTEXT_CHECKS, context_of


def test_c1_timestamp_precision_and_three_state_disclosure_eligibility():
    # 1. Precise vs precise
    assert disclosure_eligibility("2025-08-29T09:59:59-04:00", "2025-08-29T10:00:00-04:00") == ELIGIBLE
    assert disclosure_eligibility("2025-08-29T10:00:01-04:00", "2025-08-29T10:00:00-04:00") == INELIGIBLE
    # 2. Date-only vs date-only
    assert disclosure_eligibility("2025-08-29", "2025-08-29") == ELIGIBLE
    assert disclosure_eligibility("2025-08-30", "2025-08-29") == INELIGIBLE
    # 3. Date-only disclosure vs precise intraday cutoff: same day MUST be UNKNOWN (C1 §4.2)
    assert disclosure_eligibility("2025-08-29", "2025-08-29T10:00:00-04:00") == UNKNOWN
    assert disclosure_eligibility("2025-08-28", "2025-08-29T10:00:00-04:00") == ELIGIBLE
    assert disclosure_eligibility("2025-08-30", "2025-08-29T10:00:00-04:00") == INELIGIBLE
    # 4. Precise disclosure vs date-only cutoff (incl. UTC/local midnight boundary)
    assert disclosure_eligibility("2025-08-29T14:00:00Z", "2025-08-29") == ELIGIBLE
    assert disclosure_eligibility("2025-08-29T22:00:00-04:00", "2025-08-29") == UNKNOWN  # 2025-08-30T02:00Z!
    assert disclosure_eligibility("2025-08-30T01:00:00Z", "2025-08-29") == INELIGIBLE
    # 5-7. Missing disclosure, missing cutoff, invalid timestamp -> UNKNOWN
    assert disclosure_eligibility(None, "2025-08-29") == UNKNOWN
    assert disclosure_eligibility("2025-08-29", None) == UNKNOWN
    assert disclosure_eligibility("not-a-date", "2025-08-29") == UNKNOWN
    # 8. Timezone-naive datetime NEVER silently becomes UTC
    naive = TimestampValue.parse("2025-08-29T09:00:00")
    assert naive is not None and naive.precision == "naive_datetime" and naive.instant is None and not naive.tz_aware
    assert disclosure_eligibility("2025-08-29T09:00:00", "2025-08-29T10:00:00Z") == UNKNOWN
    assert disclosure_eligibility("2025-08-25T09:00:00", "2025-08-29T10:00:00Z") == ELIGIBLE
    assert disclosure_eligibility("2025-09-02T09:00:00", "2025-08-29T10:00:00Z") == INELIGIBLE
    # Explicit documented UTC upstream contract allowed when requested
    doc_utc = TimestampValue.parse("2025-08-29T09:00:00", naive_tz=timezone.utc)
    assert doc_utc is not None and doc_utc.tz_aware
    # is_after_cutoff aligns with three-state contract
    assert is_after_cutoff("2025-08-29", "2025-08-29T10:00:00-04:00") is None
    assert is_after_cutoff("2025-08-30", "2025-08-29") is True
    assert is_after_cutoff("2025-08-28", "2025-08-29") is False


def test_c3_fiscal_window_never_assumes_1231_and_handles_52_53_week_calendars():
    # Missing fiscal metadata -> unbounded, verified_calendar=False, fiscal_period_of_date returns None
    unbounded = fiscal_window_for("FY2025-Q1")
    assert unbounded is not None and unbounded.start_date is None and not unbounded.verified_calendar
    assert fiscal_period_of_date(date(2025, 1, 15), None) is None

    # Calendar FY2025 Q1
    cal = fiscal_window_for({"fiscal_year": "2025", "fiscal_period": "Q1"}, "1231")
    assert cal is not None and cal.start_date == date(2025, 1, 1) and cal.end_date == date(2025, 3, 31) and cal.verified_calendar
    assert cal.contains_date(date(2025, 1, 1)) is True and cal.contains_date(date(2025, 3, 31)) is True
    assert cal.contains_date(date(2024, 12, 31)) is False

    # Non-calendar FYE Aug 31 & Mar 31
    aug = fiscal_window_for("FY2025-Q1", "0831")
    assert aug is not None and aug.start_date == date(2024, 9, 1) and aug.end_date == date(2024, 11, 30)
    assert fiscal_period_of_date(date(2024, 9, 1), "0831") == (2025, "Q1")
    assert fiscal_period_of_date(date(2023, 9, 1), "0831") == (2024, "Q1")
    assert fiscal_period_of_date(date(2025, 6, 30), "0331") == (2026, "Q1")

    # 52/53-week calendar using actual issuer quarter ends (no overlapping quarter slack!)
    own_ends = (date(2024, 12, 29), date(2025, 3, 30), date(2025, 6, 29), date(2025, 9, 28), date(2025, 12, 28))
    q1 = fiscal_window_for("FY2025-Q1", "1231", is_52_53_week=True, own_ends=own_ends)
    q2 = fiscal_window_for("FY2025-Q2", "1231", is_52_53_week=True, own_ends=own_ends)
    assert q1 is not None and q1.start_date == date(2024, 12, 30) and q1.end_date == date(2025, 3, 30)
    assert q2 is not None and q2.start_date == date(2025, 3, 31) and q2.end_date == date(2025, 6, 29)
    assert q1.contains_date(date(2025, 3, 30)) is True and q2.contains_date(date(2025, 3, 30)) is False
    assert fiscal_period_of_date(date(2024, 12, 30), "1231", own_ends=own_ends) == (2025, "Q1")

    # Annual 53-week year ending Jan 3, 2025
    fy53 = fiscal_window_for({"fiscal_year": "2024", "fiscal_period": "FY"}, "1231", is_52_53_week=True)
    assert fy53 is not None and fy53.contains_date(date(2025, 1, 3)) is True


def test_temporal_context_separates_all_nine_concepts():
    obs = fiscal_window_for("FY2024-FY", "1231")
    tgt = fiscal_window_for("FY2025-Q1", "1231")
    tc = TemporalContext(
        observation_period=obs,
        target_period=tgt,
        effective_period=tgt,
        recast_coverage_from=fiscal_window_for("FY2023-FY", "1231"),
        recast_coverage_to=obs,
        source_reporting_period=tgt,
        referenced_period=tgt,
        disclosed_at=TimestampValue.parse("2025-05-01T20:05:00Z"),
        cutoff=TimestampValue.parse("2025-05-02"),
        known_from=TimestampValue.parse("2025-05-01T20:05:00Z"),
        feed_seq=42,
        system_published_at=TimestampValue.parse("2025-05-03T01:00:00Z"),
    )
    assert tc.observation_period != tc.effective_period
    assert tc.known_from != tc.system_published_at
    assert tc.feed_seq == 42


def test_c4_measure_family_never_implies_economic_compatibility():
    assert {"revenue", "operating_income", "assets", "users", "cash_flow", "margin", "units", "other_kpi"} <= MEASURE_FAMILIES
    assert {"operating_income", "adjusted_operating_income", "ebitda", "adjusted_ebitda", "adjusted_ebita"} <= CANONICAL_PROFIT_METRICS
    assert MEASURES["other_kpi"] == ""

    # Same family, missing canonical metrics -> family compatible (routing), economic compatibility UNRESOLVED (None)
    fam_a = SubjectContext(subject_kind="metric", measure_family="margin")
    fam_b = SubjectContext(subject_kind="metric", measure_family="margin")
    assert measure_family_compatible(fam_a, fam_b) is True
    assert measures_economically_compatible(fam_a, fam_b) is None

    # Same family, different canonical metrics -> False
    gross_m = SubjectContext(subject_kind="metric", measure_family="margin", canonical_metric="gross_margin",
                             definition_ref="def:1", basis_ref="basis:1")
    op_m = SubjectContext(subject_kind="metric", measure_family="margin", canonical_metric="operating_margin",
                          definition_ref="def:1", basis_ref="basis:1")
    assert measures_economically_compatible(gross_m, op_m) is False

    # Same canonical metric, missing definition/basis -> UNRESOLVED (None)
    ocf_a = SubjectContext(subject_kind="metric", measure_family="cash_flow", canonical_metric="operating_cash_flow")
    ocf_b = SubjectContext(subject_kind="metric", measure_family="cash_flow", canonical_metric="operating_cash_flow")
    assert measures_economically_compatible(ocf_a, ocf_b) is None

    # Same canonical metric, incompatible reporting basis or unit -> False
    rev_gross = SubjectContext(subject_kind="metric", measure_family="revenue", canonical_metric="segment_revenue",
                               definition_ref="def:1", basis_ref="basis:gross", unit="USD")
    rev_ext = SubjectContext(subject_kind="metric", measure_family="revenue", canonical_metric="segment_revenue",
                             definition_ref="def:1", basis_ref="basis:external", unit="USD")
    rev_eur = SubjectContext(subject_kind="metric", measure_family="revenue", canonical_metric="segment_revenue",
                             definition_ref="def:1", basis_ref="basis:gross", unit="EUR")
    assert measures_economically_compatible(rev_gross, rev_ext) is False
    assert measures_economically_compatible(rev_gross, rev_eur) is False

    # Valid comparable metric definitions -> True
    rev_same = SubjectContext(subject_kind="metric", measure_family="revenue", canonical_metric="segment_revenue",
                              definition_ref="def:1", basis_ref="basis:gross", unit="USD")
    assert measures_economically_compatible(rev_gross, rev_same) is True

    # Different measure families -> False
    assert measures_economically_compatible(gross_m, rev_gross) is False

    # F2: Missing unit on one or both sides -> None (unresolved), never True
    rev_no_unit = SubjectContext(subject_kind="metric", measure_family="revenue", canonical_metric="segment_revenue",
                                 definition_ref="def:1", basis_ref="basis:gross", unit=None)
    rev_blank_unit = SubjectContext(subject_kind="metric", measure_family="revenue", canonical_metric="segment_revenue",
                                    definition_ref="def:1", basis_ref="basis:gross", unit="  ")
    assert measures_economically_compatible(rev_gross, rev_no_unit) is None
    assert measures_economically_compatible(rev_no_unit, rev_blank_unit) is None

    # F2: Entity-level questions do not require metric units; entity vs metric -> False
    ent_a = SubjectContext(subject_kind="entity")
    ent_b = SubjectContext(subject_kind="entity")
    assert ent_a.valid_subject_kind is True
    assert measures_economically_compatible(ent_a, ent_b) is None
    assert measures_economically_compatible(ent_a, rev_gross) is False

    # Explicit vs ambiguous other_kpi (with explicit unit for full compatibility)
    bare_other = SubjectContext(subject_kind="metric", measure_family="other_kpi")
    named_other = SubjectContext(subject_kind="metric", measure_family="other_kpi", canonical_metric="same_store_sales",
                                 definition_ref="def:sss", basis_ref="basis:sss", unit="percent")
    named_other2 = SubjectContext(subject_kind="metric", measure_family="other_kpi", canonical_metric="same_store_sales",
                                  definition_ref="def:sss", basis_ref="basis:sss", unit="percent")
    named_other_no_unit = SubjectContext(subject_kind="metric", measure_family="other_kpi", canonical_metric="same_store_sales",
                                         definition_ref="def:sss", basis_ref="basis:sss")
    assert bare_other.valid_measure is False
    assert named_other.valid_measure is True
    assert measure_family_compatible(bare_other, named_other) is None
    assert measures_economically_compatible(bare_other, named_other) is None
    assert measures_economically_compatible(named_other, named_other_no_unit) is None
    assert measures_economically_compatible(named_other, named_other2) is True
    assert _wrong_measure("Free cash flow increased 12% in Q1.", "revenue") == "cash_flow"
    assert _wrong_measure("Segment revenue increased 5%.", "other_kpi") == "revenue"


def test_context_of_requires_subject_kind_and_rejects_bare_other_kpi():
    assert "subject_kind" in CONTEXT_CHECKS
    src = SourceText("doc1", b"<p>Segment revenue.</p>", disclosed_at="2025-05-01",
                     meta={"company_id": "cik:1", "role": "new"})
    q_missing = Question("cik:1", Line.of("A"), Line.of("A"), sources={"doc1": src}, new_sources=("doc1",),
                         old_sources=(), period={"fiscal_year": "2025", "fiscal_period": "Q1"},
                         measure="other_kpi", cutoff="2025-05-10")
    ctx_missing = context_of(q_missing, "2025-05-10")
    assert ctx_missing["subject_kind"] == "unknown"
    assert ctx_missing["measure"] == "unknown"

    q_valid = Question("cik:1", Line.of("A"), Line.of("A"), sources={"doc1": src}, new_sources=("doc1",),
                       old_sources=(), period={"fiscal_year": "2025", "fiscal_period": "Q1"},
                       measure="other_kpi", canonical_metric="net_retention_rate",
                       subject_kind="metric", cutoff="2025-05-10")
    ctx_valid = context_of(q_valid, "2025-05-10")
    assert all(v == "checked" for v in ctx_valid.values())
    assert SUBJECT_KINDS == frozenset({"entity", "metric"})
