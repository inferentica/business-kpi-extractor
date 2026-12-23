"""Eight separated financial interval, ordering, and derivation operations (FDT-S1, S0-C4).

Re-exported from `kpi_extractor.domain.periods`. Depends only on stdlib and `domain.periods` data types.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Iterable, Mapping, Sequence

from .periods import (
    FinancialPeriod,
    financial_period_id_of,
    parse_fiscal_year_parts,
)

_CONTEXT_RANK = {
    "predecessor": 1,
    "regular": 2,
    "transition": 3,
    "successor": 4,
    "combined_pro_forma": 5,
    "legacy_unknown": 6,
}
_STD_QUARTERS = {
    "Q1": frozenset({1}), "Q2": frozenset({2}), "Q3": frozenset({3}), "Q4": frozenset({4}),
    "H1": frozenset({1, 2}), "H2": frozenset({3, 4}), "9M": frozenset({1, 2, 3}), "FY": frozenset({1, 2, 3, 4}),
}
_STD_Q_BOUNDS = {"Q1": (1, 1), "Q2": (2, 2), "Q3": (3, 3), "Q4": (4, 4), "H1": (1, 2), "H2": (3, 4), "9M": (1, 3), "FY": (1, 4)}
_DURATION_BANDS = (("quarter", 80, 105), ("half", 170, 200), ("nine_months", 260, 290), ("year", 350, 380))
_ADDITIVE_RULES = frozenset({"fy_from_quarters", "h1_from_q1_q2", "h2_from_q3_q4", "ttm_from_quarters"})
_RESIDUAL_RULES = frozenset({"q4_from_fy_less_9m", "q4_from_fy_less_q1_q3", "h2_from_fy_less_h1"})
_WEIGHTED_AVG_RULES = frozenset({"day_weighted_average", "trading_day_weighted_average", "denominator_weighted_average"})
_BRIDGE_RULES = frozenset({"bridge_reconciled_sum"})
_EQUIVALENT_RULES = frozenset({"ratio_from_components", "share_of_total", "remainder"})
_GROWTH_RULES = frozenset({"yoy_growth", "qoq_growth"})


def _coerce(period: FinancialPeriod | Mapping) -> FinancialPeriod:
    return period if isinstance(period, FinancialPeriod) else FinancialPeriod.from_dict(period)


def _effective_bounds(period: FinancialPeriod) -> tuple[date | None, date | None]:
    if period.interval_kind == "instant" and period.period_end_date is not None:
        return period.period_end_date, period.period_end_date
    return period.period_start_date, period.period_end_date


def period_sort_key(period: FinancialPeriod | Mapping) -> tuple[str, int, str, int, str]:
    """1. Chronological presentation order ONLY (shorter-before-longer on equal end date)."""
    p = _coerce(period)
    eff_start, eff_end = _effective_bounds(p)
    ctx_rank = _CONTEXT_RANK.get(p.reporting_context, 6)
    fp_id = financial_period_id_of(p)
    if eff_end is None:
        return ("9999-12-31", 0, "9999-12-31", ctx_rank, fp_id)
    days_key = 0 if p.interval_kind == "instant" else (p.period_days if p.period_days is not None else 0)
    start_key = eff_start.isoformat() if eff_start is not None else "9999-12-31"
    return (eff_end.isoformat(), days_key, start_key, ctx_rank, fp_id)


def _structural_quarters(p: FinancialPeriod) -> tuple[int, frozenset[int]] | None:
    if p.is_transition_or_stub or p.reporting_context in ("transition", "predecessor", "successor"):
        return None
    year_num, suffix = parse_fiscal_year_parts(p.fiscal_year_label)
    if year_num is None or suffix != "" or p.fiscal_period_code not in _STD_QUARTERS:
        return None
    return year_num, _STD_QUARTERS[p.fiscal_period_code]


def period_overlap_state(a: FinancialPeriod | Mapping, b: FinancialPeriod | Mapping) -> str:
    """2. Interval overlap: `'overlap' | 'disjoint' | 'unknown'`."""
    pa, pb = _coerce(a), _coerce(b)
    sa, ea = _effective_bounds(pa)
    sb, eb = _effective_bounds(pb)
    if sa and ea and sb and eb:
        return "overlap" if (sa <= eb and sb <= ea) else "disjoint"
    qa, qb = _structural_quarters(pa), _structural_quarters(pb)
    if qa is None or qb is None or (pa.calendar_regime_id and pb.calendar_regime_id and pa.calendar_regime_id != pb.calendar_regime_id):
        return "unknown"
    return "disjoint" if qa[0] != qb[0] else ("overlap" if (qa[1] & qb[1]) else "disjoint")


def period_containment(outer: FinancialPeriod | Mapping, inner: FinancialPeriod | Mapping) -> str:
    """3. Interval containment: `'contains' | 'not_contains' | 'unknown'`."""
    po, pi = _coerce(outer), _coerce(inner)
    if po.interval_kind == "instant":
        if pi.interval_kind != "instant":
            return "not_contains"
        if po.period_end_date is None or pi.period_end_date is None:
            return "unknown"
        if po.reporting_context != pi.reporting_context and "legacy_unknown" not in (po.reporting_context, pi.reporting_context):
            return "not_contains"
        return "contains" if po.period_end_date == pi.period_end_date else "not_contains"
    so, eo = _effective_bounds(po)
    si, ei = _effective_bounds(pi)
    if so and eo and si and ei:
        if po.reporting_context != pi.reporting_context and "legacy_unknown" not in (po.reporting_context, pi.reporting_context):
            return "not_contains"
        return "contains" if (so <= si and ei <= eo) else "not_contains"
    qo, qi = _structural_quarters(po), _structural_quarters(pi)
    if qo is None or qi is None or (po.calendar_regime_id and pi.calendar_regime_id and po.calendar_regime_id != pi.calendar_regime_id):
        return "unknown"
    return "not_contains" if qo[0] != qi[0] else ("contains" if qi[1] <= qo[1] else "not_contains")


def is_period_equivalent(a: FinancialPeriod | Mapping, b: FinancialPeriod | Mapping) -> bool:
    """4. Exact canonical economic period equivalence."""
    return financial_period_id_of(a) == financial_period_id_of(b)


def duration_comparability(a: FinancialPeriod | Mapping, b: FinancialPeriod | Mapping, purpose: str = "yoy") -> str:
    """5. Comparable duration check: `'comparable' | 'incomparable' | 'unknown'`."""
    del purpose
    pa, pb = _coerce(a), _coerce(b)
    if pa.interval_kind == "instant" or pb.interval_kind == "instant":
        if pa.interval_kind != pb.interval_kind:
            return "incomparable"
        return "unknown" if (pa.period_end_date is None or pb.period_end_date is None) else "comparable"
    da, db = pa.period_days, pb.period_days
    if da is None or db is None:
        return "unknown"
    ba = next((name for name, lo, hi in _DURATION_BANDS if lo <= da <= hi), None)
    bb = next((name for name, lo, hi in _DURATION_BANDS if lo <= db <= hi), None)
    if ba is not None and ba == bb and not pa.is_transition_or_stub and not pb.is_transition_or_stub:
        return "comparable"
    return "comparable" if abs(da - db) <= max(2, int(min(da, db) * 0.05)) else "incomparable"


def regime_compatibility(a: FinancialPeriod | Mapping, b: FinancialPeriod | Mapping) -> str:
    """6. Calendar-regime and reporting-context compatibility: `'compatible' | 'incompatible' | 'unknown'`."""
    pa, pb = _coerce(a), _coerce(b)
    if pa.company_id != pb.company_id:
        return "incompatible"
    if pa.calendar_regime_id is None or pb.calendar_regime_id is None:
        if pa.reporting_context != pb.reporting_context and "legacy_unknown" not in (pa.reporting_context, pb.reporting_context):
            return "incompatible"
        return "unknown"
    if pa.reporting_context != pb.reporting_context:
        return "unknown" if "legacy_unknown" in (pa.reporting_context, pb.reporting_context) else "incompatible"
    return "compatible" if pa.calendar_regime_id == pb.calendar_regime_id else "incompatible"


def _structural_span(p: FinancialPeriod) -> tuple[tuple[int, int], tuple[int, int]] | None:
    year_num, suffix = parse_fiscal_year_parts(p.fiscal_year_label)
    if year_num is None or suffix != "" or p.fiscal_period_code not in _STD_Q_BOUNDS:
        return None
    lo, hi = _STD_Q_BOUNDS[p.fiscal_period_code]
    return (year_num, lo), (year_num, hi)


def window_applies_to_period(eff_from: FinancialPeriod | Mapping | None, eff_to: FinancialPeriod | Mapping | None,
                             target: FinancialPeriod | Mapping, mode: str = "exact_full") -> bool:
    """7. Financial applicability window (`'exact_full'` or `'intersects'`). Never casts `fiscal_year` by truncation."""
    if mode not in ("exact_full", "intersects"):
        raise ValueError(f"unknown window mode: {mode!r}")
    if eff_from is None and eff_to is None:
        return True
    pt = _coerce(target)
    pf = _coerce(eff_from) if eff_from is not None else None
    pto = _coerce(eff_to) if eff_to is not None else None
    ts, te = _effective_bounds(pt)
    fs, _ = _effective_bounds(pf) if pf is not None else (None, None)
    _, toe = _effective_bounds(pto) if pto is not None else (None, None)
    if ts and te and (pf is None or fs is not None) and (pto is None or toe is not None):
        w_start, w_end = fs or date.min, toe or date.max
        return (w_start <= ts and te <= w_end) if mode == "exact_full" else (w_start <= te and ts <= w_end)
    t_key = (pt.fiscal_year_label, pt.fiscal_period_code)
    f_match = pf is not None and (pf.fiscal_year_label, pf.fiscal_period_code) == t_key
    to_match = pto is not None and (pto.fiscal_year_label, pto.fiscal_period_code) == t_key
    if (f_match and (pto is None or to_match)) or (to_match and pf is None):
        return True
    t_span = _structural_span(pt)
    f_span = _structural_span(pf) if pf is not None else None
    to_span = _structural_span(pto) if pto is not None else None
    if t_span is None or (pf is not None and f_span is None) or (pto is not None and to_span is None):
        return False
    s_start = f_span[0] if f_span is not None else (0, 0)
    s_end = to_span[1] if to_span is not None else (999999, 9)
    return (s_start <= t_span[0] and t_span[1] <= s_end) if mode == "exact_full" else (s_start <= t_span[1] and t_span[0] <= s_end)


def _extract_inputs(inputs: Sequence) -> list[tuple[str, FinancialPeriod]]:
    out: list[tuple[str, FinancialPeriod]] = []
    for idx, item in enumerate(inputs):
        if isinstance(item, Mapping):
            out.append((str(item.get("name") or f"IN{idx + 1}"), _coerce(item["period"] if "period" in item else item)))
        elif isinstance(item, tuple) and len(item) == 2:
            out.append((str(item[0]), _coerce(item[1])))
        else:
            out.append((f"IN{idx + 1}", _coerce(item)))
    return out


def _contiguous_partition_problem(parts: Iterable[FinancialPeriod], cover_start: date, cover_end: date) -> str | None:
    items = list(parts)
    if not items:
        return "derivation requires at least one input period"
    for item in items:
        if item.interval_kind == "instant" or item.period_start_date is None or item.period_end_date is None:
            return f"derivation input {item.fiscal_year_label} {item.fiscal_period_code} lacks duration date bounds"
    for i, left in enumerate(items):
        for right in items[i + 1:]:
            if period_overlap_state(left, right) != "disjoint":
                return f"derivation inputs overlap: {left.fiscal_year_label} {left.fiscal_period_code} and {right.fiscal_year_label} {right.fiscal_period_code}"
    ordered = sorted(items, key=lambda p: (p.period_start_date, p.period_end_date))  # type: ignore[arg-type]
    if ordered[0].period_start_date != cover_start or ordered[-1].period_end_date != cover_end:
        return "derivation inputs do not cover the exact target interval"
    for prev, nxt in zip(ordered, ordered[1:]):
        if prev.period_end_date + timedelta(days=1) != nxt.period_start_date:  # type: ignore[operator]
            return "derivation inputs have a gap and do not form a contiguous partition"
    return None


def _check_duration_target_and_regime(rule: str, pt: FinancialPeriod, named: list[tuple[str, FinancialPeriod]]) -> str | None:
    if pt.interval_kind == "instant" or pt.period_start_date is None or pt.period_end_date is None:
        return f"rule {rule} requires dated duration target period"
    for name, inp in named:
        if regime_compatibility(inp, pt) != "compatible":
            return f"derivation input {name} has incompatible calendar regime or reporting context"
    return None


def derivation_period_problem(
    rule: str, target: FinancialPeriod | Mapping, inputs: Sequence,
    temporal_semantics: str | None = "period_flow", temporal_aggregation_rule: str | None = "sum_disjoint_flows",
) -> str | None:
    """8. Operation-specific derivation period validation (`S0-C4`, exact 17 rules). Returns refusal text or None."""
    pt, named = _coerce(target), _extract_inputs(inputs)
    if not named:
        return "derivation requires at least one input"
    if rule in _ADDITIVE_RULES:
        if (temporal_semantics is not None and temporal_semantics != "period_flow") or (
            temporal_aggregation_rule is not None and temporal_aggregation_rule != "sum_disjoint_flows"
        ):
            return f"rule {rule} requires period_flow + sum_disjoint_flows, got {temporal_semantics}/{temporal_aggregation_rule}"
        if rule == "ttm_from_quarters":
            if len(named) != 4:
                return "ttm_from_quarters requires exactly 4 quarter inputs"
            if pt.is_transition_or_stub or any(inp.is_transition_or_stub for _, inp in named):
                return "ttm_from_quarters cannot combine transition or stub periods"
        return _check_duration_target_and_regime(rule, pt, named) or _contiguous_partition_problem(
            (inp for _, inp in named), pt.period_start_date, pt.period_end_date)  # type: ignore[arg-type]
    if rule in _RESIDUAL_RULES:
        if (temporal_semantics is not None and temporal_semantics != "period_flow") or (
            temporal_aggregation_rule is not None and temporal_aggregation_rule != "sum_disjoint_flows"
        ):
            return f"rule {rule} requires period_flow + sum_disjoint_flows, got {temporal_semantics}/{temporal_aggregation_rule}"
        if len(named) < 2:
            return f"rule {rule} requires a whole period and at least one subtracted part"
        if problem := _check_duration_target_and_regime(rule, pt, named):
            return problem
        wholes = [
            (i, n, p) for i, (n, p) in enumerate(named)
            if p.interval_kind != "instant" and period_containment(p, pt) == "contains" and not is_period_equivalent(p, pt)
        ]
        if len(wholes) != 1:
            return f"rule {rule} requires a unique superset whole period containing target"
        whole_idx, whole_name, whole = wholes[0]
        parts = [(n, p) for i, (n, p) in enumerate(named) if i != whole_idx]
        if whole.period_start_date is None or whole.period_end_date is None:
            return f"whole input {whole_name} lacks duration date bounds"
        if whole.period_end_date != pt.period_end_date:
            return f"whole input {whole_name} end {whole.period_end_date} does not match target end {pt.period_end_date}"
        for name, part in parts:
            if period_containment(whole, part) != "contains":
                return f"whole input {whole_name} does not contain subtracted input {name}"
            if period_overlap_state(part, pt) != "disjoint":
                return f"subtracted input {name} overlaps target period"
        return _contiguous_partition_problem([*(p for _, p in parts), pt], whole.period_start_date, whole.period_end_date)
    if rule in _WEIGHTED_AVG_RULES:
        if (temporal_semantics is not None and temporal_semantics != "period_average") or (
            temporal_aggregation_rule is not None and temporal_aggregation_rule not in _WEIGHTED_AVG_RULES
        ):
            return f"rule {rule} requires period_average with a weighted-average aggregation rule"
        return _check_duration_target_and_regime(rule, pt, named) or _contiguous_partition_problem(
            (inp for _, inp in named), pt.period_start_date, pt.period_end_date)  # type: ignore[arg-type]
    if rule == "latest_snapshot":
        if len(named) != 1:
            return "latest_snapshot requires exactly one input"
        if temporal_semantics is not None and temporal_semantics not in ("point_in_time", "annualized_run_rate"):
            return f"latest_snapshot requires point_in_time or annualized_run_rate, got {temporal_semantics}"
        if temporal_aggregation_rule is not None and temporal_aggregation_rule != "latest_snapshot":
            return f"latest_snapshot requires latest_snapshot aggregation rule, got {temporal_aggregation_rule}"
        if pt.period_end_date is None:
            return "latest_snapshot target lacks period_end_date"
        name, inp = named[0]
        if inp.period_end_date != pt.period_end_date or regime_compatibility(inp, pt) != "compatible":
            return f"latest_snapshot input {name} does not align with target end date and regime"
        return None
    if rule in _BRIDGE_RULES:
        if temporal_semantics is not None and temporal_semantics != "period_change":
            return f"rule {rule} requires period_change, got {temporal_semantics}"
        if temporal_aggregation_rule is not None and temporal_aggregation_rule != "bridge_reconciled_sum_only":
            return f"rule {rule} requires bridge_reconciled_sum_only, got {temporal_aggregation_rule}"
        return _check_duration_target_and_regime(rule, pt, named) or _contiguous_partition_problem(
            (inp for _, inp in named), pt.period_start_date, pt.period_end_date)  # type: ignore[arg-type]
    if rule in _EQUIVALENT_RULES:
        for name, inp in named:
            if not is_period_equivalent(inp, pt):
                return f"rule {rule} input {name} is not period-equivalent to target"
        return None
    if rule in _GROWTH_RULES:
        if len(named) != 2:
            return f"rule {rule} requires exactly two inputs (current and prior)"
        (_, current), (_, prior) = named
        if not is_period_equivalent(current, pt):
            return f"rule {rule} current input is not period-equivalent to target"
        purpose = "qoq" if rule == "qoq_growth" else "yoy"
        if duration_comparability(current, prior, purpose=purpose) != "comparable":
            return f"rule {rule} inputs do not have comparable durations"
        if regime_compatibility(current, prior) != "compatible":
            return f"rule {rule} inputs do not share a compatible calendar regime"
        return None
    return f"unknown derivation rule: {rule}"
