"""Gated OwnerRefresh integration with the shared Metric Registry and Mapping Lifecycle (P4-09, B3-C6).

- Default disabled (`QUOTIVA_OWNER_REGISTRY_REFRESH` unset / 0).
- Loads actual P4-06b framework and reliability context directly from the authoritative `RegistryView`
  (never defaulting unavailable authority to verified compatibility).
- Derives real target financial periods from pending reports/releases and issuer `fiscal_year_end`
  (zero fabricated `1970 Q1` fallback; unknown target period yields explicit unavailable context & safe hold).
- Enforces execution-level holds on affected lines in the `RegistryResolution` passed to `OwnerRefresh`
  (while keeping unrelated valid lines refreshing cleanly and never blocking an issuer over one historical
  non-reliance observation).
- Unconditionally enforces `NoAi` (zero AI/OCR calls, `KPI_IDENTITY_ASSIST=1` refused, owner_spec preserved).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date

from ..domain.fiscal import fiscal_label
from ..owner.guard import NoAi
from ..owner.refresh import OwnerRefresh
from ..owner.sources import parse_sources
from ..registry.view import RegistryView, covers
from ..steps.feature_gates import read_feature_gates
from .lifecycle import classify_mapping_failure
from .owner_path import RegistryResolution, Resolved, independent_discovery, resolve_owner_sources

_ANNUAL_FORMS = frozenset({"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"})


@dataclass
class OwnerRegistryContext:
    enabled: bool
    company_id: str
    period: dict | None = None
    target_periods: list[dict] = field(default_factory=list)
    period_unavailable: bool = False
    foundation_context_available: bool = False
    approved_identities: dict[str, str] = field(default_factory=dict)
    mapping_states: dict[str, list[str]] = field(default_factory=dict)
    safe_holds: dict[str, str] = field(default_factory=dict)
    framework_holds: dict[str, str] = field(default_factory=dict)
    reliability_notes: dict[str, dict] = field(default_factory=dict)
    new_metric_candidates: list[dict] = field(default_factory=list)
    owner_spec_preserved: bool = True
    no_ai_enforced: bool = True


def owner_registry_refresh_enabled(env=None) -> bool:
    """True only when L5_PUBLISH_ENABLED, QUOTIVA_REGISTRY_DEV_PATH=1, and QUOTIVA_OWNER_REGISTRY_REFRESH=1
    are all set (and KPI_IDENTITY_ASSIST is OFF under NoAi)."""
    gates = read_feature_gates(env, no_ai=True)
    return gates.owner_registry_refresh


def resolve_target_periods(
    reports: list,
    releases: list,
    *,
    fiscal_year_end: str | None,
) -> list[dict]:
    """Derive actual target financial periods from pending reports/releases and issuer fiscal_year_end (B3-C6 §9.4).

    Never invents a fallback date (such as 1970 Q1): returns [] when fiscal_year_end or period_end is unavailable.
    """
    if not fiscal_year_end:
        return []
    seen: list[dict] = []
    seen_keys: set[tuple[str, str]] = set()
    for ref in sorted([*(reports or ()), *(releases or ())], key=lambda r: (getattr(r, "period_end", None) or date.min, getattr(r, "filed", date.min))):
        end = getattr(ref, "period_end", None)
        if end is None:
            continue
        form = str(getattr(ref, "form", "") or "").upper()
        fy, fp = fiscal_label(end, fiscal_year_end, annual=form in _ANNUAL_FORMS)
        key = (str(fy), str(fp))
        if key not in seen_keys:
            seen_keys.add(key)
            seen.append({"fiscal_year": str(fy), "fiscal_period": str(fp), "period_end": end.isoformat()})
    return seen


def _period_key(period: dict | None) -> str:
    if not period:
        return ""
    return f"{period.get('fiscal_year')}:{period.get('fiscal_period')}"


def _framework_context_key(scope_key: str, basis_ref: str | None, period: dict | None) -> tuple[str, str, str]:
    """Canonical framework lookup key `(scope_key, basis_ref, period_key)` — never bare `group_key` (CRI-04)."""
    return (scope_key, str(basis_ref or ""), _period_key(period))


def _extract_foundation_context(
    view: RegistryView,
    *,
    period: dict | None = None,
    framework_by_group: dict[str, dict] | None = None,
    framework_by_context: dict[tuple[str, str, str], dict] | None = None,
    reliability_by_series: dict[str, dict] | None = None,
) -> tuple[dict[tuple[str, str, str], dict], dict[str, dict], bool]:
    """Read P4-06b framework and period-scoped reliability metadata from `RegistryView` (B3-C6 §9.2, CRI-04)."""
    fw_map: dict[tuple[str, str, str], dict] = {}
    for base in view.bases or ():
        if period and (base.get("effective_from") or base.get("effective_to")):
            if not covers(base.get("effective_from"), base.get("effective_to"), period):
                continue
        group_key = base.get("group_key")
        if not group_key:
            ref = str(base.get("basis_ref") or "")
            parts = ref.split(":")
            group_key = parts[2] if len(parts) >= 4 else None
        if group_key:
            key = _framework_context_key(group_key, base.get("basis_ref"), period)
            fw_map[key] = {
                "scope_key": group_key,
                "basis_ref": base.get("basis_ref"),
                "framework_kind": base.get("framework_kind"),
                "analytical_group_id": base.get("analytical_group_id"),
                "adopted_for_default": base.get("adopted_for_default"),
            }
    if framework_by_group:
        for grp, info in framework_by_group.items():
            key = _framework_context_key(grp, (info or {}).get("basis_ref"), period)
            fw_map[key] = dict(info)
    if framework_by_context:
        for ctx_key, info in framework_by_context.items():
            fw_map[ctx_key] = dict(info)

    rel_map: dict[str, dict] = {}
    # Read period-scoped reliability entries from RegistryView (reliability_by_series & unresolved.reliability)
    candidate_series: set[str] = set()
    if isinstance(view.reliability_by_series, dict):
        candidate_series.update(view.reliability_by_series.keys())
    unresolved_rel = (view.unresolved or {}).get("reliability") if isinstance(view.unresolved, dict) else None
    if isinstance(unresolved_rel, dict):
        candidate_series.update(unresolved_rel.keys())
    for series_key in candidate_series:
        if "." not in series_key:
            continue
        grp, kpi = series_key.split(".", 1)
        scoped = view.reliability_for(grp, kpi, period)
        if scoped:
            rel_map[series_key] = scoped
    for m in view.mappings or ():
        if period and (m.get("effective_from") or m.get("effective_to")):
            if not covers(m.get("effective_from"), m.get("effective_to"), period):
                continue
        rel_entries = []
        if isinstance(m.get("reliability_contexts"), list):
            rel_entries.extend(rc for rc in m["reliability_contexts"] if isinstance(rc, dict))
        if isinstance(m.get("reliability_context"), dict):
            rel_entries.append(m["reliability_context"])
        for rc in rel_entries:
            if period and (rc.get("fiscal_year") is not None or rc.get("fiscal_period") is not None):
                if str(rc.get("fiscal_year") or "") != str(period.get("fiscal_year") or "") or \
                        str(rc.get("fiscal_period") or "") != str(period.get("fiscal_period") or ""):
                    continue
            rel_map[f"{m['group_key']}.{m['kpi_key']}"] = dict(rc)
            break
    if reliability_by_series:
        for series_key, raw_entry in reliability_by_series.items():
            if not isinstance(raw_entry, dict):
                continue
            if period and (raw_entry.get("fiscal_year") is not None or raw_entry.get("fiscal_period") is not None):
                if str(raw_entry.get("fiscal_year") or "") != str(period.get("fiscal_year") or "") or \
                        str(raw_entry.get("fiscal_period") or "") != str(period.get("fiscal_period") or ""):
                    continue
            rel_map[series_key] = dict(raw_entry)

    available = bool(fw_map or rel_map)
    return fw_map, rel_map, available


def evaluate_owner_registry_context(
    view: RegistryView,
    spec: dict,
    period: dict | None,
    *,
    reliability_by_series: dict[str, dict] | None = None,
    framework_by_group: dict[str, dict] | None = None,
    framework_by_context: dict[tuple[str, str, str], dict] | None = None,
) -> OwnerRegistryContext:
    """Inspect shared registry state, definition/basis/framework safety, and period-scoped P4-06b reliability."""
    fw_map, rel_map, ctx_avail = _extract_foundation_context(
        view,
        period=period,
        framework_by_group=framework_by_group,
        framework_by_context=framework_by_context,
        reliability_by_series=reliability_by_series,
    )
    ctx = OwnerRegistryContext(
        enabled=True,
        company_id=view.company_id,
        period=dict(period) if period else None,
        period_unavailable=period is None,
        foundation_context_available=ctx_avail,
    )
    sources, _ = parse_sources(spec.get("sources"))
    if period is None:
        for key in sorted(sources.lines):
            ctx.safe_holds[key] = "target financial period unavailable: cannot safely resolve registry mappings"
        return ctx

    pkey = _period_key(period)
    for key in sorted(sources.lines):
        group, kpi = key.split(".", 1)
        links = view.links_of(group, kpi, period)
        metric_id = links[0]["metric_id"] if links else None
        active_basis = links[0].get("basis_ref") if links else None
        if metric_id:
            ctx.approved_identities[key] = metric_id
        mine = [m for m in view.mappings if (m["group_key"], m["kpi_key"]) == (group, kpi)]
        ctx.mapping_states[key] = [str(m.get("state") or "unknown") for m in mine]

        # Key framework lookup by (scope_key, basis_ref, period_key) — NOT bare group_key!
        fw_candidates = [
            info for (scope, b_ref, p_k), info in fw_map.items()
            if scope == group and p_k == pkey and (not active_basis or not b_ref or b_ref == active_basis)
        ]
        for fw in fw_candidates:
            if fw.get("framework_kind") == "native_framework" and not fw.get("analytical_group_id"):
                ctx.framework_holds[key] = "unsafe native framework adoption refused: analytical_group_id missing"
                ctx.safe_holds[key] = ctx.framework_holds[key]
                break

        rel = view.reliability_for(group, kpi, period, basis_ref=active_basis) or rel_map.get(key)
        if rel:
            status = str(rel.get("reliability_status") or "no_known_non_reliance")
            ctx.reliability_notes[key] = dict(rel)
            if status in ("subject_to_non_reliance", "restated_authoritative"):
                classification = classify_mapping_failure(
                    "issuer_restatement",
                    origin="owner_spec",
                    reliability_context=rel,
                )
                ctx.reliability_notes[key]["disposition"] = classification.disposition

        for m in mine:
            # CRI-04: out-of-window historical incompatible/quarantine mappings NEVER hold a current period!
            if m.get("effective_from") or m.get("effective_to"):
                if not covers(m.get("effective_from"), m.get("effective_to"), period):
                    continue
            why = view.mapping_applies(m, period)
            if why and any(tok in why.lower() for tok in ("definition", "basis", "quarantine", "incompatible")):
                classification = classify_mapping_failure("basis_changed", origin="owner_spec", detail=why)
                ctx.safe_holds[key] = classification.reason
                break
    return ctx


def _view_enforcing_holds(view: RegistryView, held_keys: set[str]) -> RegistryView:
    """B3-C6 §9.3: exclude mappings for execution-held lines so OwnerRefresh actually holds ONLY affected lines
    (while unrelated valid lines continue refreshing cleanly)."""
    if not held_keys:
        return view
    kept_mappings = [m for m in view.mappings if f"{m['group_key']}.{m['kpi_key']}" not in held_keys]
    return replace(view, mappings=kept_mappings)


@dataclass
class RegistryPeriodResolver:
    """Per-period dynamic registry resolver for `OwnerRefresh` (FDT-S4, CRI-04).

    Resolves each period (`Q1`–`Q4`, `FY`, `9M`, `H1`/`H2`, stubs) independently against period-scoped links,
    frameworks keyed by `(scope_key, basis_ref, period_key)`, period-scoped reliability, and in-window mappings.
    """
    view: RegistryView
    spec: dict
    spec_version: int | None = None
    stored_lines: dict = field(default_factory=dict)
    target_periods: list[dict] = field(default_factory=list)
    period_unavailable: bool = False
    reliability_by_series: dict | None = None
    framework_by_group: dict | None = None
    framework_by_context: dict | None = None
    period_contexts: dict[str, OwnerRegistryContext] = field(default_factory=dict)
    env: dict | None = None
    no_ai_enforced: bool = True

    @property
    def period(self) -> dict:
        return dict(self.target_periods[0]) if self.target_periods else {}

    def resolve_for_period(self, period: dict | None, sources) -> Resolved:
        effective_period = None if (self.period_unavailable or not period) else dict(period)
        ctx = evaluate_owner_registry_context(
            self.view,
            self.spec,
            effective_period,
            reliability_by_series=self.reliability_by_series,
            framework_by_group=self.framework_by_group,
            framework_by_context=self.framework_by_context,
        )
        key = _period_key(effective_period) or "unavailable"
        self.period_contexts[key] = ctx
        held_keys = set(ctx.safe_holds) | set(ctx.framework_holds)
        enforced_view = _view_enforcing_holds(self.view, held_keys)
        resolved = resolve_owner_sources(
            sources,
            RegistryResolution(enforced_view, effective_period or {}, self.spec_version, self.stored_lines),
            env=self.env,
        )
        for line_key, reason in ctx.safe_holds.items():
            resolved.held.setdefault(line_key, reason)
        return resolved


def build_owner_registry_resolution(
    control,
    company_id: str,
    spec: dict,
    values: list[dict],
    *,
    period: dict | None = None,
    reports: list = (),
    releases: list = (),
    fiscal_year_end: str | None = None,
    env=None,
    reliability_by_series: dict[str, dict] | None = None,
    framework_by_group: dict[str, dict] | None = None,
    framework_by_context: dict[tuple[str, str, str], dict] | None = None,
) -> tuple[RegistryPeriodResolver | None, OwnerRegistryContext]:
    """Build per-period `RegistryPeriodResolver` for `OwnerRefresh` when `QUOTIVA_OWNER_REGISTRY_REFRESH=1`."""
    if not owner_registry_refresh_enabled(env):
        return None, OwnerRegistryContext(enabled=False, company_id=company_id)
    guarded = control if isinstance(control, NoAi) else NoAi(control)
    views = RegistryView.from_answer(guarded.call("l5_registry"))
    view = views.get(company_id) or RegistryView(company_id)
    derived_periods = resolve_target_periods(reports, releases, fiscal_year_end=fiscal_year_end)
    target_period = dict(period) if period else (derived_periods[0] if derived_periods else None)

    context = evaluate_owner_registry_context(
        view,
        spec,
        target_period,
        reliability_by_series=reliability_by_series,
        framework_by_group=framework_by_group,
        framework_by_context=framework_by_context,
    )
    context.target_periods = derived_periods or ([dict(target_period)] if target_period else [])
    stored_lines = ((spec.get("sources") or {}).get("lines") or {}) if isinstance(spec.get("sources"), dict) else {}

    resolver = RegistryPeriodResolver(
        view=view,
        spec=spec,
        spec_version=spec.get("version"),
        stored_lines=stored_lines,
        target_periods=list(context.target_periods),
        period_unavailable=target_period is None,
        reliability_by_series=reliability_by_series,
        framework_by_group=framework_by_group,
        framework_by_context=framework_by_context,
        period_contexts={_period_key(target_period) or "unavailable": context},
        env=env,
    )
    return resolver, context


def run_gated_owner_refresh(
    control,
    company_id: str,
    symbol: str,
    spec: dict,
    values: list[dict],
    filings: dict,
    reports: list,
    releases: list,
    *,
    facts,
    document,
    period: dict | None = None,
    fiscal_year_end: str | None = None,
    env=None,
    reliability_by_series: dict[str, dict] | None = None,
    framework_by_group: dict[str, dict] | None = None,
    framework_by_context: dict[tuple[str, str, str], dict] | None = None,
    discovery_facts=None,
    discovery_end: date | None = None,
    discovery_duration: str = "quarter",
) -> tuple[object, OwnerRegistryContext]:
    """Execute `OwnerRefresh` under unconditional `NoAi` with per-period gated registry resolution,
    execution-enforced holds, and independent new-metric discovery (zero AI/OCR calls)."""
    guarded = control if isinstance(control, NoAi) else NoAi(control)
    if env is not None:
        read_feature_gates(env, no_ai=True)
    resolution, ctx = build_owner_registry_resolution(
        guarded,
        company_id,
        spec,
        values,
        period=period,
        reports=reports,
        releases=releases,
        fiscal_year_end=fiscal_year_end,
        env=env,
        reliability_by_series=reliability_by_series,
        framework_by_group=framework_by_group,
        framework_by_context=framework_by_context,
    )
    refresh = OwnerRefresh(
        symbol,
        spec,
        values,
        filings,
        facts=facts,
        document=document,
        registry=resolution,
    )
    plan = refresh.plan(reports, releases)
    if resolution is not None:
        for p_ctx in resolution.period_contexts.values():
            ctx.approved_identities.update(p_ctx.approved_identities)
            ctx.framework_holds.update(p_ctx.framework_holds)
            ctx.reliability_notes.update(p_ctx.reliability_notes)
    for k, reason in getattr(refresh, "registry_held", {}).items():
        ctx.safe_holds.setdefault(k, reason)
    if ctx.enabled and discovery_facts is not None and discovery_end is not None:
        raw_sources, _ = parse_sources(spec.get("sources"))
        ctx.new_metric_candidates = independent_discovery(raw_sources, discovery_facts, discovery_end, discovery_duration)
    return plan, ctx
