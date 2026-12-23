"""V2 / FDT historical state provider obeying the 24-component capability matrix (P4-10, OD-3).

Strictly separates:
- **Market As-of** (`market_cutoff` + `cutoff_precision`: `notice_eligibility_at(...) = 'eligible'` and `period_end <= cutoff`)
- **System As-of** (`system_as_of_feed_seq` / `system_as_of_at`: what Quotiva had recorded or served by that sequence/time)

Capability matrix evaluation, cutoff precision normalization, and leakage guards live in `v2_capabilities.py`
and are re-exported here for caller convenience. Executes strictly read-only on local databases only.
"""
from __future__ import annotations

import json
import os
import subprocess
from datetime import date
from typing import Iterable

from .state_provider import InexactState
from .v2_capabilities import (  # noqa: F401 - re-exported public API
    ALL_CAPABILITY_NAMES,
    CAPABILITY_BY_NAME,
    CAPABILITY_MATRIX,
    NOT_EXACT_BY_DEFAULT,
    CapabilitySpec,
    evaluate_capabilities,
    normalize_market_cutoff,
    v2_future_dates,
)


def validate_local_db(host: str, database: str) -> None:
    """Refuse non-local hosts and prod-like database names."""
    if host not in ("127.0.0.1", "localhost") and not host.startswith("/"):
        raise ValueError(f"refusing non-local host {host}")
    if "prod" in database.lower():
        raise ValueError(f"refusing database {database}")


def _v2_sql() -> str:
    """Read-only PG17 query separating Market As-of (`cutoff_ts`, `cutoff_precision`) from System As-of (`feed_seq`, `system_at`)."""
    return """
with params as (
  select :'symbol'::text as sym,
         :'cutoff_date'::date as cutoff_date,
         :'cutoff_ts'::timestamptz as cutoff_ts,
         :'cutoff_precision'::text as cutoff_precision,
         nullif(:'feed_seq', '')::bigint as p_seq,
         nullif(:'system_at', '')::timestamptz as p_sys_at
), eff as (
  select case
           when p.p_seq is not null then p.p_seq
           else coalesce((select max(b.feed_seq) from publication.batches b where b.system_published_at <= p.cutoff_ts), 0)
         end as eff_seq,
         case
           when p.p_sys_at is not null then p.p_sys_at
           when p.p_seq is not null then (select b.system_published_at from publication.batches b where b.feed_seq = p.p_seq limit 1)
           else null::timestamptz
         end as eff_sys_at
    from params p
), co as (
  select coalesce(
           (select s.company_id from public.business_kpi_specs s, params p where upper(s.symbol) = upper(p.sym) limit 1),
           (select c.company_id from public.companies c, params p where c.company_id = p.sym limit 1),
           (select e.company_id from registry.entities e, params p where e.company_id = p.sym limit 1),
           (select p.sym from params p)
         ) as company_id,
         (select c.cik::text from public.companies c where c.company_id = (
            select s.company_id from public.business_kpi_specs s, params p where upper(s.symbol) = upper(p.sym) limit 1)) as cik
), reg as (
  select registry.company_view(co.company_id, eff.eff_seq, p.cutoff_ts) as view
    from co, params p, eff
), ev_dates as (
  select e.observation_id,
         min(e.source_published_at) as source_published_at,
         bool_or(e.contract_version >= 2) as has_v2_ev,
         bool_or(e.completeness = 'legacy_unverified') as has_legacy_ev
    from publication.evidence e
    join publication.observations o on o.observation_id = e.observation_id
    cross join co
    cross join params p
    cross join eff
   where o.company_id = co.company_id
     and registry.recorded_by(e.batch_id, eff.eff_seq)
     and e.source_published_at is not null
     and publication.notice_eligibility_at(
           e.source_published_at,
           coalesce(e.source_published_precision, 'second'),
           coalesce(nullif(e.source_published_zone, ''), 'UTC'),
           p.cutoff_ts,
           p.cutoff_precision
         ) = 'eligible'
   group by e.observation_id
), obs as (
  select o.observation_id, o.company_id, o.group_key, o.kpi_key, o.fiscal_year, o.fiscal_period,
         o.period_end, o.value, o.unit, o.currency, o.definition_ref, o.basis_ref, o.origin,
         o.role, o.financial_period_id, o.unit_descriptor, b.feed_seq, b.system_published_at,
         ed.source_published_at,
         case
           when o.origin = 'legacy' or coalesce(ed.has_legacy_ev, false) or not coalesce(ed.has_v2_ev, false)
             then 'legacy_unknown'
           else 'verified_v2'
         end as evidence_status
    from publication.observations o
    join publication.batches b on b.batch_id = o.batch_id
    join ev_dates ed on ed.observation_id = o.observation_id
    cross join co
    cross join params p
    cross join eff
   where o.company_id = co.company_id
     and b.feed_seq <= eff.eff_seq
     and o.period_end <= p.cutoff_date
   order by o.group_key, o.kpi_key, o.period_end, o.basis_ref, b.feed_seq
), served as (
  -- Strictly System As-of: NO market period_end filter here.
  select s.*
    from co
    cross join eff
    cross join lateral publication.served_at(co.company_id, eff.eff_sys_at) s
   where eff.eff_sys_at is not null
), docs as (
  select d.document_ref, d.company_id, d.cik, d.accession, d.document, d.document_type, d.form,
         d.content_sha256, d.disclosed_at, d.disclosed_precision, d.disclosed_zone, d.ingested_at, b.feed_seq
    from publication.source_documents d
    join publication.batches b on b.batch_id = d.batch_id
    cross join co
    cross join params p
    cross join eff
   where d.company_id = co.company_id
     and b.feed_seq <= eff.eff_seq
     and d.disclosed_at is not null
     and publication.notice_eligibility_at(
           d.disclosed_at,
           coalesce(d.disclosed_precision, 'unknown'),
           coalesce(nullif(d.disclosed_zone, ''), 'UTC'),
           p.cutoff_ts,
           p.cutoff_precision
         ) = 'eligible'
   order by d.disclosed_at, d.document_ref
), tax as (
  select tv.taxonomy_version, tv.manifest_sha256, tv.approved_by,
         (select s.state from registry.taxonomy_version_states s
            join publication.batches sb on sb.batch_id = s.batch_id, eff
           where s.taxonomy_version = tv.taxonomy_version and sb.feed_seq <= eff.eff_seq
           order by sb.feed_seq desc, s.seq desc limit 1) as state
    from registry.taxonomy_versions tv
    join publication.batches b on b.batch_id = tv.batch_id, eff
   where b.feed_seq <= eff.eff_seq
   order by tv.taxonomy_version
), fps as (
  select fp.financial_period_id, fp.calendar_regime_id, fp.fiscal_year_label, fp.fiscal_period_code,
         fp.period_classification, fp.reporting_cadence, fp.reporting_context,
         fp.period_start_date, fp.period_end_date, fp.period_days, fp.is_transition_or_stub, fp.origin
    from registry.financial_periods fp
    join publication.batches b on b.batch_id = fp.batch_id
    cross join co
    cross join params p
    cross join eff
   where fp.company_id = co.company_id
     and b.feed_seq <= eff.eff_seq
     and fp.period_end_date <= p.cutoff_date
   order by fp.period_end_date, fp.financial_period_id
), reg_cal as (
  select cr.calendar_regime_id, cr.regime_key, cr.calendar_type, cr.nominal_fye_mmdd,
         cr.year_naming_offset, cr.effective_start_date, cr.effective_end_date, cr.known_from
    from registry.calendar_regimes cr
    join publication.batches b on b.batch_id = cr.batch_id
    cross join co
    cross join params p
    cross join eff
   where cr.company_id = co.company_id
     and b.feed_seq <= eff.eff_seq
     and cr.known_from is not null
     and publication.notice_eligibility_at(cr.known_from, 'second', 'UTC', p.cutoff_ts, p.cutoff_precision) = 'eligible'
   order by cr.effective_start_date, cr.calendar_regime_id
), notices as (
  select dn.notice_id, dn.notice_kind, dn.resolution_mode, dn.source_form, dn.notice_accession,
         dn.document_ref, dn.known_from, dn.known_from_precision, dn.known_from_zone, dn.scope_clauses,
         dn.resolves_notice_id, dn.reverses, dn.reversal_kind
    from publication.disclosure_notices dn
    join publication.batches b on b.batch_id = dn.batch_id
    cross join co
    cross join params p
    cross join eff
   where dn.company_id = co.company_id
     and b.feed_seq <= eff.eff_seq
     and dn.known_from is not null
     and publication.notice_eligibility_at(
           dn.known_from,
           coalesce(dn.known_from_precision, 'unknown'),
           coalesce(nullif(dn.known_from_zone, ''), 'UTC'),
           p.cutoff_ts,
           p.cutoff_precision
         ) = 'eligible'
   order by dn.known_from, dn.notice_id
), keys as (
  select ka.group_key, ka.kpi_key, ka.public_group, ka.public_line, ka.relationship_id, b.feed_seq
    from publication.key_assignments ka
    join publication.batches b on b.batch_id = ka.batch_id
    cross join co
    cross join eff
   where ka.company_id = co.company_id
     and b.feed_seq <= eff.eff_seq
   order by ka.public_group, ka.public_line, ka.group_key, ka.kpi_key
), key_cont as (
  select pk.public_group, pk.public_line,
         registry.key_lookup(co.company_id, pk.public_group, pk.public_line) as lookup
    from (select distinct public_group, public_line from keys) pk, co
), v1_spec as (
  select version, groups, names, owner_edited_at, left_out, checks, model, sources, created_at
    from public.business_kpi_specs s, co, params p
   where s.company_id = co.company_id and s.created_at <= p.cutoff_ts
   order by s.version desc limit 1
), v1_filings as (
  select f.accession, f.filed_at, f.period_end, f.source_url, f.registrant_name,
         case when f.processed_at <= p.cutoff_ts then f.status end as status,
         case when f.processed_at <= p.cutoff_ts then f.spec_version end as spec_version,
         case when f.processed_at <= p.cutoff_ts then f.attempts end as attempts,
         case when f.processed_at <= p.cutoff_ts then f.notes end as notes,
         case when f.processed_at <= p.cutoff_ts then f.value_count end as value_count
    from public.business_kpi_filings f, co, params p
   where f.company_id = co.company_id and f.filed_at <= p.cutoff_date
)
select json_build_object(
  'company_id', (select company_id from co),
  'cik', (select cik from co),
  'source', 'v2_local',
  'market_cutoff', :'market_cutoff',
  'market_cutoff_precision', :'cutoff_precision',
  'system_as_of_feed_seq', (select p_seq from params),
  'system_as_of_at', (select p_sys_at from params),
  'system_as_of_resolved_at', (select eff_sys_at from eff),
  'effective_feed_seq', (select eff_seq from eff),
  'max_feed_seq', coalesce((select max(b.feed_seq) from publication.batches b, eff
                             where b.feed_seq <= eff.eff_seq), 0),
  'registry', (select view from reg),
  'observations', coalesce((select json_agg(obs) from obs), '[]'::json),
  'system_served_observations', coalesce((select json_agg(served) from served), '[]'::json),
  'source_documents', coalesce((select json_agg(docs) from docs), '[]'::json),
  'taxonomy_versions', coalesce((select json_agg(tax) from tax), '[]'::json),
  'financial_periods', coalesce((select json_agg(fps) from fps), '[]'::json),
  'calendar_regimes', coalesce((select json_agg(reg_cal) from reg_cal), '[]'::json),
  'disclosure_notices', coalesce((select json_agg(notices) from notices), '[]'::json),
  'key_assignments', coalesce((select json_agg(keys) from keys), '[]'::json),
  'key_continuity', coalesce((select json_agg(key_cont) from key_cont), '[]'::json),
  'spec', (select row_to_json(v1_spec) from v1_spec),
  'values', '[]'::json,
  'filings', coalesce((select json_agg(v1_filings) from v1_filings), '[]'::json),
  'curations', '[]'::json,
  'schema_capabilities', json_build_object(
    'company_view', to_regprocedure('registry.company_view(text,bigint,timestamptz)') is not null,
    'key_lookup', to_regprocedure('registry.key_lookup(text,text,text)') is not null,
    'observations', to_regclass('publication.observations') is not null,
    'source_documents', to_regclass('publication.source_documents') is not null,
    'taxonomy_versions', to_regclass('registry.taxonomy_versions') is not null,
    'financial_periods', to_regclass('registry.financial_periods') is not null,
    'calendar_regimes', to_regclass('registry.calendar_regimes') is not null,
    'classification_assertions', to_regclass('registry.classification_assertions') is not null,
    'entity_hierarchy_edges', to_regclass('registry.entity_hierarchy_edges') is not null,
    'entity_annotations', to_regclass('registry.entity_annotations') is not null,
    'analytical_groups', to_regclass('registry.analytical_groups') is not null,
    'analytical_group_constraints', to_regclass('registry.analytical_group_constraints') is not null,
    'framework_parents', to_regclass('publication.framework_parents') is not null,
    'key_assignments', to_regclass('publication.key_assignments') is not null,
    'disclosure_notices', to_regclass('publication.disclosure_notices') is not null,
    'unit_descriptors', exists (select 1 from information_schema.columns
                                where table_schema='publication' and table_name='observations'
                                  and column_name='unit_descriptor'),
    'publish_refusals', to_regclass('publication.publish_refusals') is not null
  )
);
"""


def finalize_v2(
    state: dict,
    market_cutoff: date | str,
    *,
    required_components: Iterable[str] | None = None,
    strict_exact: bool = False,
) -> dict:
    """Validate leakage and attach 24-component capability metadata to a V2 state payload."""
    cutoff_d, cutoff_ts, precision = normalize_market_cutoff(market_cutoff)
    registry = state.get("registry") if isinstance(state.get("registry"), dict) else {}
    assertions = state.get("classification_assertions")
    if assertions is None:
        assertions = registry.get("classification_assertions") or []
    caps = state.get("schema_capabilities") if isinstance(state.get("schema_capabilities"), dict) else {}
    # Pre-S2 classification explicitly returns "unknown" (never fabricated).
    classification_status = state.get("classification_status")
    if not classification_status:
        classification_status = "asserted" if (caps.get("classification_assertions") and assertions) else "unknown"
    enriched = {
        **state,
        "market_cutoff": state.get("market_cutoff") or (cutoff_ts if precision == "timestamp" else cutoff_d.isoformat()),
        "market_cutoff_precision": state.get("market_cutoff_precision") or precision,
        "classification_assertions": assertions,
        "classification_status": classification_status,
        "publish_refusals_available": bool(caps.get("publish_refusals", False)),
    }
    if leaks := v2_future_dates(enriched, market_cutoff):
        raise InexactState("V2 state carries dates after market_cutoff: " + "; ".join(leaks[:5]))
    cap_report = evaluate_capabilities(enriched, required_components=required_components)
    if strict_exact and not cap_report["exact"]:
        raise InexactState("strict_exact refused: missing/unsupported components: " + ", ".join(cap_report["missing_components"]))
    return {**enriched, **cap_report}


class V2LocalStateProvider:
    """Read-only local PG17 V2 historical state provider separating Market As-of from System As-of."""

    def __init__(
        self,
        market_cutoff: date | str,
        *,
        system_as_of_feed_seq: int | None = None,
        system_as_of_at: str | None = None,
        database: str = "quotiva_template",
        host: str = "127.0.0.1",
        port: str = "54329",
        user: str = "postgres",
        required_components: Iterable[str] | None = None,
        strict_exact: bool = False,
    ):
        validate_local_db(host, database)
        cutoff_d, cutoff_ts, precision = normalize_market_cutoff(market_cutoff)
        self.market_cutoff = market_cutoff
        self.cutoff: date = cutoff_d
        self.cutoff_ts = cutoff_ts
        self.cutoff_precision = precision
        self.system_as_of_feed_seq = system_as_of_feed_seq
        self.system_as_of_at = system_as_of_at
        self.database, self.host, self.port, self.user = database, host, port, user
        self.required_components = tuple(required_components) if required_components is not None else None
        self.strict_exact = strict_exact

    def raw(self, symbol: str) -> dict:
        cmd = [
            "psql", "-h", self.host, "-p", self.port, "-U", self.user,
            "-X", "-At", "-v", "ON_ERROR_STOP=1",
            "-v", f"symbol={symbol}",
            "-v", f"market_cutoff={self.cutoff_ts if self.cutoff_precision == 'timestamp' else self.cutoff.isoformat()}",
            "-v", f"cutoff_date={self.cutoff.isoformat()}",
            "-v", f"cutoff_ts={self.cutoff_ts}",
            "-v", f"cutoff_precision={self.cutoff_precision}",
            "-v", f"feed_seq={'' if self.system_as_of_feed_seq is None else self.system_as_of_feed_seq}",
            "-v", f"system_at={self.system_as_of_at or ''}",
            "-d", self.database,
        ]
        env = {**os.environ, "PGOPTIONS": "-c default_transaction_read_only=on"}
        out = subprocess.run(cmd, input=_v2_sql(), capture_output=True, text=True, check=True, env=env)
        return json.loads(out.stdout.strip())

    def state(self, symbol: str) -> dict:
        return finalize_v2(
            self.raw(symbol),
            self.market_cutoff,
            required_components=self.required_components,
            strict_exact=self.strict_exact,
        )
