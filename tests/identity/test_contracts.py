"""Unit and contract tests for Phase 4 shared temporal, subject, and measure contracts (`P4-01`)."""
from __future__ import annotations

from datetime import date

import pytest

from kpi_extractor.identity.contracts import (
    CANONICAL_PROFIT_METRICS,
    MEASURE_FAMILIES,
    MEASURES,
    SUBJECT_KINDS,
    FiscalWindow,
    SubjectContext,
    TemporalContext,
    TimestampValue,
    fiscal_period_of_date,
    fiscal_window_for,
    is_after_cutoff,
    measures_economically_compatible,
)
from kpi_extractor.identity.passages import SourceText
from kpi_extractor.identity.proposals import _wrong_measure
from kpi_extractor.identity.resolver import Question
from kpi_extractor.identity.statements import Line
from kpi_extractor.identity.validation import CONTEXT_CHECKS, context_of


def test_timestamp_preserves_precision_and_never_fabricates_time():
    d = TimestampValue.parse("2025-02-15")
    assert d is not None and d.precision == "date" and d.instant is None and d.day == date(2025, 2, 15)

    dt = TimestampValue.parse("2025-02-15T16:30:00Z")
    assert dt is not None and dt.precision == "datetime" and dt.instant is not None and dt.day == date(2025, 2, 15)

    # Same day: datetime vs datetime compares exact instants; date-only vs datetime compares calendar days.
    assert is_after_cutoff("2025-02-15T17:00:00Z", "2025-02-15T16:30:00Z") is True
    assert is_after_cutoff("2025-02-15T15:00:00Z", "2025-02-15T16:30:00Z") is False
    assert is_after_cutoff("2025-02-15", "2025-02-15T16:30:00Z") is False
    assert is_after_cutoff("2025-02-16", "2025-02-15T23:59:59Z") is True
    assert is_after_cutoff(None, "2025-02-15") is None


def test_fiscal_window_supports_calendar_non_calendar_and_52_53_week():
    # Calendar FY2025 Q1
    cal = fiscal_window_for({"fiscal_year": "2025", "fiscal_period": "Q1"}, "1231")
    assert cal is not None and cal.start_date == date(2025, 1, 1) and cal.end_date == date(2025, 3, 31)
    assert cal.contains_date(date(2025, 1, 15)) is True
    assert cal.contains_date(date(2024, 12, 31)) is False

    # Non-calendar FYE Aug 31 (e.g., Accenture / Costco style): FY2025 Q1 starts Sep 1, 2024
    aug = fiscal_window_for("FY2025-Q1", "0831")
    assert aug is not None and aug.start_date == date(2024, 9, 1) and aug.end_date == date(2024, 11, 30)
    assert fiscal_period_of_date(date(2024, 9, 1), "0831") == (2025, "Q1")
    assert fiscal_period_of_date(date(2023, 9, 1), "0831") == (2024, "Q1")

    # Non-calendar FYE Mar 31 (e.g., Alibaba): FY2026 Q1 starts Apr 1, 2025
    mar = fiscal_window_for("FY2026-Q1", "0331")
    assert mar is not None and mar.start_date == date(2025, 4, 1) and mar.end_date == date(2025, 6, 30)
    assert fiscal_period_of_date(date(2025, 6, 30), "0331") == (2026, "Q1")

    # 52/53-week calendar slack: year ending Dec 29, 2024 still falls in FY2024 FY window when flagged
    w52 = fiscal_window_for({"fiscal_year": "2024", "fiscal_period": "FY"}, "1231", is_52_53_week=True)
    assert w52 is not None and w52.contains_date(date(2025, 1, 3)) is True
    strict_cal = fiscal_window_for({"fiscal_year": "2024", "fiscal_period": "FY"}, "1231", is_52_53_week=False)
    assert strict_cal is not None and strict_cal.contains_date(date(2025, 1, 3)) is False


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


def test_measures_taxonomy_distinguishes_family_definition_and_other_kpi():
    assert {"revenue", "operating_income", "assets", "users", "cash_flow", "margin", "units", "other_kpi"} <= MEASURE_FAMILIES
    assert {"operating_income", "adjusted_operating_income", "ebitda", "adjusted_ebitda", "adjusted_ebita"} <= CANONICAL_PROFIT_METRICS
    assert MEASURES["other_kpi"] == ""

    # Related profit measures share a family but are NOT economically compatible when canonical definitions differ.
    op_inc = SubjectContext(subject_kind="metric", measure_family="operating_income", canonical_metric="operating_income")
    adj_ebitda = SubjectContext(subject_kind="metric", measure_family="operating_income", canonical_metric="adjusted_ebitda")
    assert measures_economically_compatible(op_inc, adj_ebitda) is False

    # `other_kpi` never acts as an escape hatch without explicit canonical_metric.
    bare_other = SubjectContext(subject_kind="metric", measure_family="other_kpi")
    named_other = SubjectContext(subject_kind="metric", measure_family="other_kpi", canonical_metric="same_store_sales")
    assert bare_other.valid_measure is False
    assert named_other.valid_measure is True
    assert measures_economically_compatible(bare_other, named_other) is None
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
