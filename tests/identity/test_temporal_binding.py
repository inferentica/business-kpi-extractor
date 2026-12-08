"""Acceptance tests for Phase 4 exact temporal evidence binding and cutoff enforcement (`P4-02`)."""
from __future__ import annotations

import json
from datetime import date

import pytest

from kpi_extractor.identity.contracts import TemporalContext, TimestampValue, fiscal_window_for
from kpi_extractor.identity.passages import Passage, SourceText
from kpi_extractor.identity.proposals import _wrong_period, parse_proposal, proposal_context, validate
from kpi_extractor.identity.resolver import DECIDED, PROPOSED, UNRESOLVED, Question, resolve
from kpi_extractor.identity.statements import Line
from kpi_extractor.identity.temporal import TemporalBinding, bind_passage_time, eligible_sources, temporal_problem
from kpi_extractor.identity.validation import VerifierAnswer, _omitted_conflicts, authenticate, validate_v2
from tests.identity.conftest import synthetic


def _doc(key: str, *paragraphs: str, disclosed_at: str = "2025-05-01",
         reporting_period: dict | None = None, fiscal_year_end: str | None = None,
         role: str = "new", meta: dict | None = None) -> SourceText:
    base = synthetic(key, *paragraphs)
    return SourceText(key, base.raw, base.url, disclosed_at=disclosed_at,
                      reporting_period=reporting_period, fiscal_year_end=fiscal_year_end,
                      meta={"company_id": "co_fixture", "role": role, **(meta or {})})


def _prop(type_: str, quotes: list[tuple[str, str, str]]) -> object:
    return parse_proposal(json.dumps({
        "proposal_id": "syn-t",
        "provenance": "synthetic",
        "type": type_,
        "explanation": "SYNTHETIC",
        "quotations": [{"document": d, "text": t, "purpose": p} for d, t, p in quotes],
    }))


class _YesVerifier:
    def __init__(self, span: str):
        self.span = span
        self.seen = []

    def verify(self, request):
        self.seen.append(request)
        pid = request.passages[0].id if request.passages else ""
        return VerifierAnswer("yes", pid, self.span)


# 1. Prior-year comparative footnotes & removal of +-1 tolerance / comparative escape
@pytest.mark.parametrize("purpose", [
    "relationship", "scope", "basis", "reclassification", "split", "merger",
    "continuity", "conflict", "definition", "new_definition",
])
def test_prior_year_comparative_footnote_rejected_across_all_purposes(purpose):
    prior = "In fiscal 2023, the Company realigned Widgets to include legacy tools."
    new = _doc("new", prior, reporting_period={"fiscal_year": "2025", "fiscal_period": "FY"}, disclosed_at="2026-03-01")
    q = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), sources={"new": new},
                 new_sources=("new",), old_sources=(),
                 period={"fiscal_year": "2025", "fiscal_period": "FY"}, cutoff="2026-06-30")
    assert temporal_problem(prior, purpose, q, new) is not None


def test_no_plus_minus_one_year_tolerance_and_no_comparative_year_escape():
    # FY2024 transition must NOT pass for FY2025 (previously passed via abs(y - year) <= 1).
    prior_1y = "In fiscal 2024, the Company moved Gadgets into Widgets."
    assert _wrong_period(prior_1y, {"fiscal_year": "2025", "fiscal_period": "FY"}) == [2024]

    # Mentioning comparative 2025 figures must NOT rescue a 2023 transition.
    comparative = "In fiscal 2023, Widgets was reorganized, and comparative 2025 results reflect this structure."
    assert _wrong_period(comparative, {"fiscal_year": "2025", "fiscal_period": "FY"}) == [2023]

    # Same-year quarter mismatch fails; coarser annual FY2025 does NOT establish a Q1 2025 transition (C3),
    # whereas a Q1 2025 transition DOES cover an FY2025 target.
    q2_text = "Effective Q2 2025, Widgets includes Gadgets."
    assert _wrong_period(q2_text, {"fiscal_year": "2025", "fiscal_period": "Q1"}) == [2025]
    fy_text = "In fiscal 2025, Widgets includes Gadgets."
    assert _wrong_period(fy_text, {"fiscal_year": "2025", "fiscal_period": "Q1"}) == [2025]
    assert _wrong_period(q2_text, {"fiscal_year": "2025", "fiscal_period": "FY"}) == []


# 2. Undated historical reviews (Tier 5 fails closed; NEVER inherits source.reporting_period)
def test_undated_historical_review_fails_closed_and_does_not_inherit_reporting_period():
    undated = "Widgets historically included hardware and consulting services from an earlier realignment."
    old = _doc("old", "The Widgets segment includes widget hardware.", disclosed_at="2024-05-01",
               reporting_period={"fiscal_year": "2024", "fiscal_period": "Q1"}, role="old")
    new = _doc("new", undated, "The Widgets segment includes widget hardware and consulting services.",
               disclosed_at="2025-05-01", reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"}, role="new")
    q = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), sources={"old": old, "new": new},
                 new_sources=("new",), old_sources=("old",), measure="revenue",
                 period={"fiscal_year": "2025", "fiscal_period": "Q1"}, subject_kind="metric", cutoff="2025-06-30")

    binding = bind_passage_time(undated, new, q)
    assert binding.tier == 5 and binding.period is None

    prop = _prop("REDEFINED", [
        ("new", undated, "relationship"),
        ("old", "The Widgets segment includes widget hardware.", "old_definition"),
        ("new", "The Widgets segment includes widget hardware and consulting services.", "new_definition"),
    ])
    verifier = _YesVerifier(undated)
    out, report = validate_v2(prop, q, verifier)
    assert out.outcome != DECIDED
    assert all(undated not in p.text for r in verifier.seen for p in r.passages)
    assert any("undated passage" in s for s in report.sufficiency)

    # Timeless definitional sentences remain allowed for definition purposes.
    assert temporal_problem("The Widgets segment includes widget hardware.", "old_definition", q, old) is None
    assert temporal_problem("The Widgets segment includes widget hardware and consulting services.",
                            "new_definition", q, new) is None


# 3. Relative fiscal-period expressions (Tier 2)
def test_relative_fiscal_period_expressions_resolve_via_tier2():
    q_text = "Beginning this quarter, the Gadgets business was folded into Widgets."
    y_text = "During the current fiscal year, Widgets was realigned to include Gadgets."
    src_q1 = _doc("new", q_text, y_text, reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"})
    src_q2 = _doc("new2", q_text, reporting_period={"fiscal_year": "2025", "fiscal_period": "Q2"})
    src_fy = _doc("new_fy", q_text, y_text, reporting_period={"fiscal_year": "2025", "fiscal_period": "FY"})
    q = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), sources={"new": src_q1},
                 new_sources=("new",), old_sources=(), period={"fiscal_year": "2025", "fiscal_period": "Q1"})

    b_q = bind_passage_time(q_text, src_q1, q)
    assert b_q.tier == 2 and b_q.period is not None and (b_q.period.fiscal_year, b_q.period.fiscal_period) == (2025, "Q1")
    assert temporal_problem(q_text, "relationship", q, src_q1) is None

    b_y = bind_passage_time(y_text, src_q1, q)
    assert b_y.tier == 2 and b_y.period is not None and (b_y.period.fiscal_year, b_y.period.fiscal_period) == (2025, "FY")
    # Coarser FY2025 statement cannot establish a Q1 2025 transition, but satisfies an FY2025 target or Q1 definition (C3).
    assert temporal_problem(y_text, "relationship", q, src_q1) is not None
    assert temporal_problem(y_text, "definition", q, src_q1) is None
    q_fy = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), sources={"new": src_q1},
                    new_sources=("new",), old_sources=(), period={"fiscal_year": "2025", "fiscal_period": "FY"})
    assert temporal_problem(y_text, "relationship", q_fy, src_q1) is None

    # Wrong quarter on source reporting_period -> rejected; relative quarter in annual FY -> ambiguous fail-closed.
    assert temporal_problem(q_text, "relationship", q, src_q2) is not None
    b_amb = bind_passage_time(q_text, src_fy, q)
    assert b_amb.tier == 5 and b_amb.ambiguous is True
    assert temporal_problem(q_text, "relationship", q, src_fy) is not None


# 4. Non-calendar fiscal years (Aug 31, Mar 31 FYEs)
def test_non_calendar_fiscal_years_aug_31_and_mar_31():
    aug_text = "Effective September 1, 2024, Gadgets was moved into Widgets."
    aug_src = _doc("new", aug_text, disclosed_at="2024-12-20", fiscal_year_end="0831",
                   reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"})
    q_aug_ok = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), sources={"new": aug_src},
                        new_sources=("new",), old_sources=(), fiscal_year_end="0831",
                        period={"fiscal_year": "2025", "fiscal_period": "Q1"})
    q_aug_wrong = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), sources={"new": aug_src},
                           new_sources=("new",), old_sources=(), fiscal_year_end="0831",
                           period={"fiscal_year": "2024", "fiscal_period": "Q1"})
    b_aug = bind_passage_time(aug_text, aug_src, q_aug_ok)
    assert b_aug.tier == 1 and b_aug.date_value == date(2024, 9, 1)
    assert b_aug.period is not None and (b_aug.period.fiscal_year, b_aug.period.fiscal_period) == (2025, "Q1")
    assert temporal_problem(aug_text, "relationship", q_aug_ok, aug_src) is None
    assert temporal_problem(aug_text, "relationship", q_aug_wrong, aug_src) is not None

    # Mar 31 FYE: April 1, 2025 is FY2026 Q1; March 31, 2025 is FY2025 Q4.
    mar_text = "Effective April 1, 2025, Cloud was combined into Enterprise."
    mar_old_text = "Effective March 31, 2025, Cloud was combined into Enterprise."
    mar_src = _doc("new", mar_text, mar_old_text, disclosed_at="2025-08-01", fiscal_year_end="0331",
                   reporting_period={"fiscal_year": "2026", "fiscal_period": "Q1"})
    q_mar = Question("co_fixture", Line.of("Enterprise"), Line.of("Enterprise"), sources={"new": mar_src},
                     new_sources=("new",), old_sources=(), fiscal_year_end="0331",
                     period={"fiscal_year": "2026", "fiscal_period": "Q1"})
    assert temporal_problem(mar_text, "relationship", q_mar, mar_src) is None
    assert temporal_problem(mar_old_text, "relationship", q_mar, mar_src) is not None


# 5. 52/53-week fiscal calendars
def test_52_53_week_fiscal_calendar_effective_day1_vs_year_end():
    src = _doc("new", disclosed_at="2025-05-01", fiscal_year_end="1231",
               reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"},
               meta={"is_52_53_week": True})
    q_2025 = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), sources={"new": src},
                      new_sources=("new",), old_sources=(), fiscal_year_end="1231",
                      effective_period=fiscal_window_for("FY2025-Q1", "1231", is_52_53_week=True))
    q_2024 = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), sources={"new": src},
                      new_sources=("new",), old_sources=(), fiscal_year_end="1231",
                      effective_period=fiscal_window_for("FY2024-FY", "1231", is_52_53_week=True))

    # Day 1 of new year (Jan 1, 2025) must NOT be conflated with 52/53-week FY2024 year-end.
    day1 = "Effective January 1, 2025, Widgets includes Gadgets."
    b1 = bind_passage_time(day1, src, q_2025)
    assert b1.period is not None and (b1.period.fiscal_year, b1.period.fiscal_period) == (2025, "Q1")
    assert temporal_problem(day1, "relationship", q_2025, src) is None
    assert temporal_problem(day1, "relationship", q_2024, src) is not None

    # 52-week period ended Jan 3, 2025 IS FY2024 FY.
    ended = "For the 52 weeks ended January 3, 2025, Widgets included hardware and tools."
    b_end = bind_passage_time(ended, src, q_2024)
    assert b_end.period is not None and (b_end.period.fiscal_year, b_end.period.fiscal_period) == (2024, "FY")
    assert temporal_problem(ended, "relationship", q_2024, src) is None
    assert temporal_problem(ended, "relationship", q_2025, src) is not None


# 6. Current-year transitions supporting prior-year recasts
def test_current_year_transition_supports_prior_year_recast():
    tc = TemporalContext(
        observation_period=fiscal_window_for("FY2024-FY", "1231"),
        target_period=fiscal_window_for("FY2025-FY", "1231"),
        effective_period=fiscal_window_for("FY2025-FY", "1231"),
        recast_coverage_from=fiscal_window_for("FY2023-FY", "1231"),
        recast_coverage_to=fiscal_window_for("FY2024-FY", "1231"),
        cutoff=TimestampValue.parse("2026-06-30"),
    )
    src = _doc("new", disclosed_at="2026-03-01", reporting_period={"fiscal_year": "2025", "fiscal_period": "FY"})
    q = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), sources={"new": src},
                 new_sources=("new",), old_sources=(), temporal=tc, cutoff="2026-06-30")
    recast_text = "In fiscal 2025, prior-year 2024 segment results were recast to reflect the realignment."
    assert temporal_problem(recast_text, "recast", q, src) is None

    # Negative: post-cutoff disclosure rejected for recast.
    late_src = _doc("late", disclosed_at="2026-07-05", reporting_period={"fiscal_year": "2025", "fiscal_period": "FY"})
    assert temporal_problem(recast_text, "recast", q, late_src) is not None

    # Negative: observation period outside recast coverage rejected.
    tc_out = TemporalContext(
        observation_period=fiscal_window_for("FY2022-FY", "1231"),
        target_period=fiscal_window_for("FY2025-FY", "1231"),
        effective_period=fiscal_window_for("FY2025-FY", "1231"),
        recast_coverage_from=fiscal_window_for("FY2023-FY", "1231"),
        recast_coverage_to=fiscal_window_for("FY2024-FY", "1231"),
    )
    q_out = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), sources={"new": src}, temporal=tc_out)
    assert temporal_problem(recast_text, "recast", q_out, src) is not None


# 7. Multiple transitions in a single filing (accepts target-period, rejects prior-year)
def test_multiple_transitions_in_single_filing_accepts_target_and_rejects_prior():
    old_change = "In fiscal 2023, we moved the Legacy business into the Tools segment."
    new_change = "Effective Q1 2025, we moved the Gadgets business from Tools into the Widgets segment."
    old_doc = _doc("old", "The Widgets segment includes widget hardware.", disclosed_at="2024-05-01",
                   reporting_period={"fiscal_year": "2024", "fiscal_period": "Q1"}, role="old")
    new_doc = _doc("new", old_change, new_change, "The Widgets segment includes widget hardware and gadgets.",
                   disclosed_at="2025-05-01", reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"}, role="new")
    q = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), sources={"old": old_doc, "new": new_doc},
                 new_sources=("new",), old_sources=("old",), measure="revenue",
                 period={"fiscal_year": "2025", "fiscal_period": "Q1"}, subject_kind="metric", cutoff="2025-06-30")

    # Validator rejects the 2023 transition and accepts the Q1 2025 transition.
    assert temporal_problem(old_change, "relationship", q, new_doc) is not None
    assert temporal_problem(new_change, "relationship", q, new_doc) is None
    bad_prop = _prop("REDEFINED", [("new", old_change, "relationship"),
                                   ("old", "The Widgets segment includes widget hardware.", "old_definition"),
                                   ("new", "The Widgets segment includes widget hardware and gadgets.", "new_definition")])
    assert validate_v2(bad_prop, q)[0].outcome != DECIDED

    # Deterministic resolver filters out the 2023 statement and resolves on the Q1 2025 statement.
    res = resolve(q)
    assert (res.outcome, res.type) == (DECIDED, "REDEFINED")
    assert any("Effective Q1 2025" in p.text for _, p in res.quotes)


# 8. Post-cutoff disclosures excluded across resolve(), proposal_context(), _omitted_conflicts(), authenticate()
def test_post_cutoff_disclosures_excluded_everywhere():
    old_doc = _doc("old", "The Widgets segment includes widget hardware.", disclosed_at="2025-02-01", role="old")
    in_doc = _doc("in_time", "Widgets revenue grew 5%.", disclosed_at="2025-05-01T16:00:00Z",
                  reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"}, role="new")
    late_doc = _doc("late", "Effective Q1 2025, the Company renamed the segment formerly known as Widgets to Devices.",
                    "The Devices segment includes widget hardware.",
                    "The Widgets segment is otherwise unchanged.",
                    disclosed_at="2025-05-01T18:00:00Z",
                    reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"}, role="new")
    q = Question("co_fixture", Line.of("Widgets"), Line.of("Devices"),
                 sources={"old": old_doc, "in_time": in_doc, "late": late_doc},
                 new_sources=("in_time", "late"), old_sources=("old",),
                 measure="revenue", period={"fiscal_year": "2025", "fiscal_period": "Q1"},
                 subject_kind="metric", cutoff="2025-05-01T17:00:00Z")

    assert list(eligible_sources(q)) == ["old", "in_time"]
    assert resolve(q).outcome == UNRESOLVED
    ctx = proposal_context(q)
    assert all(item["document"] != "late" for item in ctx)

    late_quote = "Effective Q1 2025, the Company renamed the segment formerly known as Widgets to Devices."
    prop = _prop("RENAMED", [("late", late_quote, "relationship")])
    auth, refused = authenticate(prop, q)
    assert auth == [] and any("after the cutoff" in r for r in refused)

    # _omitted_conflicts must not see statements in post-cutoff sources.
    assert _omitted_conflicts(_prop("REDEFINED", []), q, []) == []


# 9. Ambiguous or missing temporal context (plus Tiers 3 and 4)
def test_ambiguous_or_missing_temporal_context_fails_closed_and_tiers_3_4():
    src = _doc("new", "In fiscal 2023 and fiscal 2025, Widgets was reorganized.",
               "Widgets was realigned.",
               disclosed_at="2025-05-01", reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"})
    q = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), sources={"new": src},
                 new_sources=("new",), old_sources=(), period={"fiscal_year": "2025", "fiscal_period": "Q1"})

    amb = "In fiscal 2023 and fiscal 2025, Widgets was reorganized."
    b_amb = bind_passage_time(amb, src, q)
    assert b_amb.tier == 5 and b_amb.ambiguous is True and b_amb.period is None
    assert temporal_problem(amb, "relationship", q, src) is not None

    # Tier 3 (referenced_period) and Tier 4 (locator context_period) bind when present; Tier 5 fails closed when absent.
    plain = "Widgets was realigned."
    p3 = Passage("new", "text", {"block_id": "b0"}, plain, True, referenced_period={"fiscal_year": "2025", "fiscal_period": "Q1"})
    p4 = Passage("new", "text", {"block_id": "b0", "context_period": {"fiscal_year": "2025", "fiscal_period": "Q1"}}, plain, True)
    p5 = Passage("new", "text", {"block_id": "b0"}, plain, True)

    assert bind_passage_time(plain, src, q, p3).tier == 3 and temporal_problem(plain, "relationship", q, src, p3) is None
    assert bind_passage_time(plain, src, q, p4).tier == 4 and temporal_problem(plain, "relationship", q, src, p4) is None
    assert isinstance(bind_passage_time(plain, src, q, p5), TemporalBinding)
    assert bind_passage_time(plain, src, q, p5).tier == 5
    assert temporal_problem(plain, "relationship", q, src, p5) is not None
    assert temporal_problem(plain, "relationship", q, None, p5, require_transition_binding=True) is not None


# C1: 3-state disclosure eligibility, naive/mixed precision, and non-widening cutoff enforcement
def test_c1_strict_disclosure_eligibility_and_non_widening_cutoff():
    from kpi_extractor.identity.temporal import effective_cutoff_of
    from kpi_extractor.identity.validation import validate_v2

    prior = _doc("prior", "Effective Q1 2025, Widgets includes Gadgets.", disclosed_at="2025-04-30", role="new")
    same_day_date = _doc("same_date", "Effective Q1 2025, Widgets includes Gadgets.", disclosed_at="2025-05-01", role="new")
    naive_ts = _doc("naive", "Effective Q1 2025, Widgets includes Gadgets.", disclosed_at="2025-05-01T10:00:00", role="new")
    missing_ts = _doc("missing", "Effective Q1 2025, Widgets includes Gadgets.", disclosed_at=None, role="new")
    tz_ok = _doc("tz_ok", "Effective Q1 2025, Widgets includes Gadgets.", disclosed_at="2025-05-01T11:30:00-04:00", role="new")
    tz_late = _doc("tz_late", "Effective Q1 2025, Widgets includes Gadgets.", disclosed_at="2025-05-01T13:30:00-04:00", role="new")

    q = Question(
        "co_fixture", Line.of("Widgets"), Line.of("Widgets"),
        sources={"prior": prior, "same_date": same_day_date, "naive": naive_ts, "missing": missing_ts, "tz_ok": tz_ok, "tz_late": tz_late},
        new_sources=("prior", "same_date", "naive", "missing", "tz_ok", "tz_late"), old_sources=(),
        measure="revenue", period={"fiscal_year": "2025", "fiscal_period": "Q1"},
        subject_kind="metric", cutoff="2025-05-01T16:00:00Z",
    )
    elig = eligible_sources(q)
    assert set(elig.keys()) == {"prior", "tz_ok"}

    # Explicit wider cutoff must NEVER widen question's authoritative cutoff; tighter cutoff is allowed,
    # including same-day intraday precision tightening and unparseable fail-closed preservation.
    assert effective_cutoff_of(q, "2025-12-31T23:59:59Z") == "2025-05-01T16:00:00Z"
    assert effective_cutoff_of(q, "2025-05-01T18:00:00Z") == "2025-05-01T16:00:00Z"
    assert effective_cutoff_of(q, "2025-05-01T14:00:00Z") == "2025-05-01T14:00:00Z"
    assert effective_cutoff_of(q, "2025-05-01") == "2025-05-01T16:00:00Z"
    assert effective_cutoff_of(q, "2025-04-15") == "2025-04-15"
    assert effective_cutoff_of(q, "not-a-timestamp") == "not-a-timestamp"
    assert eligible_sources(q, "not-a-timestamp") == {}

    # Strict validation refuses same-day date-only disclosure against intraday timestamp cutoff,
    # and context_of marks naive datetime disclosures as unknown.
    prop = _prop("REDEFINED", [("same_date", "Effective Q1 2025, Widgets includes Gadgets.", "relationship")])
    _, report = validate_v2(prop, q, strict=True)
    assert any("unknown" in r.lower() for r in report.authenticity)
    assert report.context["disclosure"] == "unknown"


# C2: No strict-mode bypass via require_transition_binding=False in deterministic resolver
def test_c2_deterministic_resolver_fails_closed_on_undated_phase4_transition():
    old_doc = _doc("old", "The Widgets segment includes widget hardware.", disclosed_at="2025-02-01", role="old",
                   reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"})
    undated_new = _doc("new",
                       "Widgets was redefined to include the Gadgets business.",
                       "The Widgets segment includes widget hardware and Gadgets.",
                       disclosed_at="2025-05-01",
                       reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"}, role="new")
    tc = TemporalContext(
        target_period=fiscal_window_for("FY2025-Q1", "1231"),
        source_reporting_period=fiscal_window_for("FY2025-Q1", "1231"),
        cutoff=TimestampValue.parse("2025-06-30"),
    )
    q_undated = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"),
                         sources={"old": old_doc, "new": undated_new},
                         new_sources=("new",), old_sources=("old",),
                         measure="revenue", subject_kind="metric", temporal=tc, cutoff="2025-06-30")
    res_undated = resolve(q_undated)
    assert res_undated.outcome != DECIDED

    dated_new = _doc("new",
                     "Effective Q1 2025, Widgets was redefined to include the Gadgets business.",
                     "The Widgets segment includes widget hardware and Gadgets.",
                     disclosed_at="2025-05-01",
                     reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"}, role="new")
    q_dated = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"),
                       sources={"old": old_doc, "new": dated_new},
                       new_sources=("new",), old_sources=("old",),
                       measure="revenue", subject_kind="metric", temporal=tc, cutoff="2025-06-30")
    res_dated = resolve(q_dated)
    assert (res_dated.outcome, res_dated.type) == (DECIDED, "REDEFINED")


# C3: No silent "1231" default, directional period sufficiency, and target_period precedence/conflict
def test_c3_no_default_calendar_directional_sufficiency_and_target_precedence():
    from kpi_extractor.identity.temporal import target_period_conflict, target_period_of

    # Missing fiscal_year_end: calendar date fails closed (never defaults to 1231), direct fiscal label still binds.
    q_no_fye = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), sources={},
                        new_sources=(), old_sources=(), period={"fiscal_year": "2025", "fiscal_period": "Q1"})
    b_cal = bind_passage_time("Effective September 1, 2024, Widgets includes Gadgets.", None, q_no_fye)
    assert b_cal.tier == 5 and b_cal.ambiguous is True and b_cal.period is None
    assert temporal_problem("Effective September 1, 2024, Widgets includes Gadgets.", "relationship", q_no_fye) is not None

    b_label = bind_passage_time("Effective Q1 2025, Widgets includes Gadgets.", None, q_no_fye)
    assert b_label.tier == 1 and b_label.period is not None and (b_label.period.fiscal_year, b_label.period.fiscal_period) == (2025, "Q1")
    assert temporal_problem("Effective Q1 2025, Widgets includes Gadgets.", "relationship", q_no_fye) is None

    # TemporalContext.target_period takes precedence over legacy Question.period, never conflates observation_period,
    # and flags conflicting target_period vs period.
    tc_only = TemporalContext(
        target_period=fiscal_window_for("FY2025-Q2"),
        observation_period=fiscal_window_for("FY2024-Q2"),
    )
    q_tc = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), sources={},
                    new_sources=(), old_sources=(), temporal=tc_only)
    tp = target_period_of(q_tc)
    assert tp is not None and (tp.fiscal_year, tp.fiscal_period) == (2025, "Q2")

    q_conflict = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), sources={},
                          new_sources=(), old_sources=(), temporal=tc_only,
                          period={"fiscal_year": "2025", "fiscal_period": "Q1"})
    tp_pref = target_period_of(q_conflict)
    assert tp_pref is not None and (tp_pref.fiscal_year, tp_pref.fiscal_period) == (2025, "Q2")
    assert target_period_conflict(q_conflict) is not None
    assert temporal_problem("Effective Q2 2025, Widgets includes Gadgets.", "relationship", q_conflict) is not None

    # Tier 3 passage.referenced_date with explicit fiscal_year_end and 52/53-week own_ends binds cleanly (no TypeError).
    src_w52 = _doc("w52", "Widgets was realigned.", fiscal_year_end="0831",
                   meta={"is_52_53_week": True, "own_ends": ["2025-05-11"]})
    p_ref = Passage("w52", "text", {"block_id": "b0"}, "Widgets was realigned.", True, referenced_date="2025-05-11")
    b_ref = bind_passage_time("Widgets was realigned.", src_w52, None, p_ref)
    assert b_ref.tier == 3 and b_ref.period is not None and (b_ref.period.fiscal_year, b_ref.period.fiscal_period) == (2025, "Q3")


# F1: Explicit strict vs legacy evaluation contract (no silent permissive fallback)
def test_f1_strict_vs_legacy_contract_fails_closed_on_missing_or_invalid_context():
    from kpi_extractor.identity.temporal import effective_cutoff_of
    from kpi_extractor.identity.validation import validate_v2

    old_doc = _doc("old", "The Widgets segment includes widget hardware.", disclosed_at="2025-02-01", role="old")
    new_doc = _doc("new",
                   "Effective Q1 2025, Widgets was redefined to include the Gadgets business.",
                   "The Widgets segment includes widget hardware and Gadgets.",
                   disclosed_at="2025-05-01", role="new")

    # 1. Strict evaluation with no cutoff -> fails closed (eligible_sources={}, resolve UNRESOLVED, validate_v2 refused)
    q_no_cutoff = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"),
                           sources={"old": old_doc, "new": new_doc}, new_sources=("new",), old_sources=("old",),
                           period={"fiscal_year": "2025", "fiscal_period": "Q1"}, measure="revenue", subject_kind="metric")
    assert eligible_sources(q_no_cutoff, strict=True) == {}
    res_no_cutoff = resolve(q_no_cutoff, strict=True)
    assert res_no_cutoff.outcome == UNRESOLVED and res_no_cutoff.validation_mode == "strict"
    assert any("cutoff" in m for m in res_no_cutoff.missing)
    prop = _prop("REDEFINED", [
        ("new", "Effective Q1 2025, Widgets was redefined to include the Gadgets business.", "relationship"),
        ("old", "The Widgets segment includes widget hardware.", "old_definition"),
        ("new", "The Widgets segment includes widget hardware and Gadgets.", "new_definition"),
    ])
    v_no_cutoff, rep_no_cutoff = validate_v2(prop, q_no_cutoff, strict=True)
    assert v_no_cutoff.outcome != DECIDED and v_no_cutoff.validation_mode == "strict"
    assert any("cutoff" in a for a in rep_no_cutoff.authenticity)

    # 2. Strict evaluation with invalid/naive cutoff -> fails closed
    q_bad_cutoff = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"),
                            sources={"old": old_doc, "new": new_doc}, new_sources=("new",), old_sources=("old",),
                            period={"fiscal_year": "2025", "fiscal_period": "Q1"}, cutoff="2025-05-01T10:00:00")
    assert eligible_sources(q_bad_cutoff, strict=True) == {}
    assert resolve(q_bad_cutoff, strict=True).outcome == UNRESOLVED

    # 3. Strict evaluation with missing target period -> fails closed
    q_no_period = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"),
                           sources={"old": old_doc, "new": new_doc}, new_sources=("new",), old_sources=("old",),
                           cutoff="2025-06-30")
    assert resolve(q_no_period, strict=True).outcome == UNRESOLVED
    assert temporal_problem("Effective Q1 2025, Widgets includes Gadgets.", "relationship", q_no_period, strict=True) is not None

    # 4. Strict evaluation with insufficient disclosure precision (date-only same-day vs intraday cutoff) -> fails closed
    q_imprecise = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"),
                           sources={"old": old_doc, "new": new_doc}, new_sources=("new",), old_sources=("old",),
                           period={"fiscal_year": "2025", "fiscal_period": "Q1"}, cutoff="2025-05-01T14:00:00Z")
    assert "new" not in eligible_sources(q_imprecise, strict=True)
    assert resolve(q_imprecise, strict=True).outcome == UNRESOLVED

    # 5. Explicit legacy compatibility preserves legacy behavior and marks validation_mode == "legacy"
    res_legacy = resolve(q_no_cutoff, strict=False)
    assert (res_legacy.outcome, res_legacy.type, res_legacy.validation_mode) == (DECIDED, "REDEFINED", "legacy")
    v_legacy, _ = validate_v2(prop, q_no_cutoff, strict=False)
    assert v_legacy.validation_mode == "legacy"

    # 6. Valid strict evaluation succeeds and marks validation_mode == "strict"
    q_valid = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"),
                       sources={"old": old_doc, "new": new_doc}, new_sources=("new",), old_sources=("old",),
                       period={"fiscal_year": "2025", "fiscal_period": "Q1"}, cutoff="2025-06-30",
                       measure="revenue", subject_kind="metric")
    res_valid = resolve(q_valid, strict=True)
    assert (res_valid.outcome, res_valid.type, res_valid.validation_mode) == (DECIDED, "REDEFINED", "strict")

    # 7. Conflicting/widening cutoff arguments never widen authoritative cutoff
    assert effective_cutoff_of(q_valid, "2026-12-31") == "2025-06-30"
    assert effective_cutoff_of(q_valid, "2025-04-01") == "2025-04-01"
