"""Where an evaluation's company state comes from, separate from its mode (owner, 2026-12-05).

Modes (`evaluate.EvalControl`): reader, cold, warm. Environments (this module):
- `PlaneStateProvider`: the control plane's `symbol_state` (production state; a production-connected evaluation run,
  authorized per run).
- `LocalStateProvider`: the retained private D-2 snapshot or an isolated rehearsal database on this machine, read-only,
  AS OF a historical cutoff. It refuses any host but this machine and any database named like production.

It is an approximation of the state at the cutoff, not an exact reconstruction (closure review 2026-12-05): V1 keeps
current rows, so a state is rebuilt by filtering and masking them. What it does:
- The spec: the latest version created by the cutoff. A version row edited after the cutoff (`owner_edited_at`) holds
  later edits that cannot be undone; the provider refuses it (`InexactState`) unless the caller allows inexact state,
  and then reports it.
- Values: rows for periods ended, filed, first seen and holding their current value (`value_since`) by the cutoff. An
  owner decision taken after the cutoff is masked (the row stays, without the decision), never used. A row's
  `validation_status` is undated: a later rejection removes a row that existed at the cutoff (an omission, reported), and
  a status changed after the cutoff (`updated_at`) is masked to null.
- Filings: filed by the cutoff; their processing fields (status, attempts, notes, value count, spec version) are masked
  when processed after the cutoff.
- Not reconstructed (empty): curations, statements, the previous spec, owner rejections, learned rules, and any registry
  state. A warm run on this state lacks what those would add.
Every state carries `exact: false` and its `limitations`, and passes `future_dates` (nothing dated after the cutoff).
The cutoff is also the run's `today` (SymbolPipeline), and an offline filing source must serve only filings filed by then.
"""
from __future__ import annotations

import json
import os
import subprocess
from datetime import date

NOT_RECONSTRUCTED = ("curations", "statements", "previousSpec", "ownerRejected", "learnedRules", "registry")


class InexactState(ValueError):
    """The local state cannot stand for the cutoff without later information (a spec edited after it)."""


class PlaneStateProvider:
    """The control plane's state (production)."""

    def __init__(self, plane):
        self.plane = plane

    def state(self, symbol: str) -> dict:
        return self.plane.call("symbol_state", symbol=symbol)


_SQL = """
with co as (select company_id, cik from public.companies where company_id = (
              select company_id from public.business_kpi_specs where upper(symbol) = upper(:'symbol') limit 1)),
spec as (select version, groups, names, owner_edited_at, left_out, checks, model, sources, created_at
           from public.business_kpi_specs s, co where s.company_id = co.company_id and s.created_at <= :'cutoff'::timestamptz
          order by s.version desc limit 1),
vals as (select v.group_key, v.kpi_key, v.fiscal_year, v.fiscal_period, v.period_end, v.value, v.unit, v.currency, v.method,
                case when v.updated_at > :'cutoff'::timestamptz then null else v.validation_status end validation_status,
                case when v.owner_decided_at <= :'cutoff'::timestamptz then v.owner_decision end owner_decision,
                case when v.owner_decided_at <= :'cutoff'::timestamptz then v.owner_decided_at end owner_decided_at,
                v.group_label, v.kpi_label, v.locator, v.source_accession, v.filed_at,
                coalesce(v.first_seen_at, v.filed_at) first_seen_at, coalesce(v.value_since, v.filed_at) value_since
           from public.business_kpi_values v, co
          where v.company_id = co.company_id and coalesce(v.validation_status, '') <> 'rejected'
            and v.period_end <= :'cutoff'::date and v.filed_at <= :'cutoff'::timestamptz
            and coalesce(v.first_seen_at, v.filed_at) <= :'cutoff'::timestamptz
            and coalesce(v.value_since, v.filed_at) <= :'cutoff'::timestamptz),
gone as (select count(*) n from public.business_kpi_values v, co
          where v.company_id = co.company_id and v.validation_status = 'rejected' and v.filed_at <= :'cutoff'::timestamptz
            and v.updated_at > :'cutoff'::timestamptz),
masked as (select count(*) filter (where v.updated_at > :'cutoff'::timestamptz) status_masked,
                  count(*) filter (where v.owner_decided_at > :'cutoff'::timestamptz) decisions_masked
             from public.business_kpi_values v, co where v.company_id = co.company_id and v.filed_at <= :'cutoff'::timestamptz),
fils as (select f.accession, f.filed_at, f.period_end, f.source_url, f.registrant_name,
                case when f.processed_at <= :'cutoff'::timestamptz then f.status end status,
                case when f.processed_at <= :'cutoff'::timestamptz then f.spec_version end spec_version,
                case when f.processed_at <= :'cutoff'::timestamptz then f.attempts end attempts,
                case when f.processed_at <= :'cutoff'::timestamptz then f.notes end notes,
                case when f.processed_at <= :'cutoff'::timestamptz then f.value_count end value_count
           from public.business_kpi_filings f, co where f.company_id = co.company_id and f.filed_at <= :'cutoff'::timestamptz)
select json_build_object('cik', (select cik::text from co), 'spec', (select row_to_json(spec) from spec),
  'values', coalesce((select json_agg(vals) from vals), '[]'), 'filings', coalesce((select json_agg(fils) from fils), '[]'),
  'curations', '[]'::json, 'statements', '[]'::json, 'previousSpec', null, 'ownerRejected', '[]'::json, 'learnedRules', '[]'::json,
  'as_of', :'cutoff', 'source', 'local',
  'counts', json_build_object('rejected_after_cutoff', (select n from gone), 'status_masked', (select status_masked from masked),
                              'decisions_masked', (select decisions_masked from masked)))
"""

# Fields that date a state's rows: none may be after the cutoff.
_DATED = {"spec": ("created_at", "owner_edited_at"), "values": ("period_end", "filed_at", "first_seen_at", "value_since",
                                                                "owner_decided_at"),
          "filings": ("filed_at", "period_end")}


def future_dates(state: dict, cutoff: date) -> list[str]:
    """Every date in the state after the cutoff (the leakage guard): empty for a usable state."""
    out = []
    limit = cutoff.isoformat()
    rows = {"spec": [state.get("spec") or {}], "values": state.get("values") or [], "filings": state.get("filings") or []}
    for section, fields in _DATED.items():
        for row in rows[section]:
            for name in fields:
                value = row.get(name)
                if value and str(value)[:10] > limit:
                    out.append(f"{section}.{name} {str(value)[:10]} > {limit}"
                               + (f" ({row.get('group_key')}.{row.get('kpi_key')} {row.get('fiscal_year')}{row.get('fiscal_period')})"
                                  if section == "values" else ""))
    return out


def finalize(state: dict, cutoff: date, allow_inexact: bool = False) -> dict:
    """The state with its limitations; refused when it would carry later information."""
    limitations = [f"not reconstructed: {name}" for name in NOT_RECONSTRUCTED]
    spec = state.get("spec") or {}
    edited = spec.get("owner_edited_at")
    if edited and str(edited)[:10] > cutoff.isoformat():
        why = f"spec version {spec.get('version')} was edited {str(edited)[:10]}, after the cutoff: its lists hold later edits"
        if not allow_inexact:
            raise InexactState(why)
        limitations.append(why)
        spec = {**spec, "owner_edited_at": None}
        state = {**state, "spec": spec}
    counts = state.get("counts") or {}
    if counts.get("rejected_after_cutoff"):
        limitations.append(f"{counts['rejected_after_cutoff']} values rejected after the cutoff are left out (they may "
                           "have been served at the cutoff)")
    if counts.get("status_masked"):
        limitations.append(f"{counts['status_masked']} values changed after the cutoff: their validation status is unknown")
    if counts.get("decisions_masked"):
        limitations.append(f"{counts['decisions_masked']} owner decisions taken after the cutoff are masked")
    if leaks := future_dates(state, cutoff):
        raise InexactState("the state carries dates after the cutoff: " + "; ".join(leaks[:5]))
    return {**state, "exact": False, "limitations": limitations}


class LocalStateProvider:
    """A warm evaluation's starting state from the local D-2 snapshot or rehearsal database, as of `cutoff`."""

    def __init__(self, cutoff: date, database: str = "quotiva_rehearsal", host: str = "127.0.0.1", port: str = "54329",
                 user: str = "postgres", allow_inexact: bool = False):
        if host not in ("127.0.0.1", "localhost") and not host.startswith("/"):
            raise ValueError(f"refusing non-local host {host}")
        if "prod" in database.lower():
            raise ValueError(f"refusing database {database}")
        self.cutoff, self.database, self.host, self.port, self.user = cutoff, database, host, port, user
        self.allow_inexact = allow_inexact

    def raw(self, symbol: str) -> dict:
        out = subprocess.run(["psql", "-h", self.host, "-p", self.port, "-U", self.user, "-X", "-At", "-v", "ON_ERROR_STOP=1",
                              "-v", f"symbol={symbol}", "-v", f"cutoff={self.cutoff.isoformat()}", "-d", self.database],
                             input=_SQL, capture_output=True, text=True, check=True, env={**os.environ, "PGOPTIONS": "-c default_transaction_read_only=on"})
        return json.loads(out.stdout.strip())

    def state(self, symbol: str) -> dict:
        return finalize(self.raw(symbol), self.cutoff, self.allow_inexact)


V1LocalStateProvider = LocalStateProvider


def provider_from_env(plane) -> object:
    """`KPI_EVAL_STATE=local|v2_local` (with `KPI_EVAL_CUTOFF=YYYY-MM-DD`, optional `KPI_EVAL_STATE_DB`,
    `KPI_EVAL_ALLOW_INEXACT=1`, `KPI_EVAL_FEED_SEQ`, `KPI_EVAL_STRICT_EXACT=1`) or the control plane."""
    kind = os.environ.get("KPI_EVAL_STATE")
    if kind == "v2_local":
        cutoff = os.environ.get("KPI_EVAL_CUTOFF")
        if not cutoff:
            raise ValueError("a local V2 warm state needs KPI_EVAL_CUTOFF (no state without a historical cutoff)")
        from .v2_state_provider import V2LocalStateProvider

        raw_seq = os.environ.get("KPI_EVAL_FEED_SEQ", "").strip()
        feed_seq = int(raw_seq) if raw_seq else None
        return V2LocalStateProvider(
            cutoff,
            system_as_of_feed_seq=feed_seq,
            system_as_of_at=os.environ.get("KPI_EVAL_SYSTEM_AT") or None,
            database=os.environ.get("KPI_EVAL_STATE_DB", "quotiva_template"),
            strict_exact=os.environ.get("KPI_EVAL_STRICT_EXACT") == "1",
        )
    if kind == "local":
        cutoff = os.environ.get("KPI_EVAL_CUTOFF")
        if not cutoff:
            raise ValueError("a local warm state needs KPI_EVAL_CUTOFF (no state without a historical cutoff)")
        return LocalStateProvider(date.fromisoformat(cutoff), os.environ.get("KPI_EVAL_STATE_DB", "quotiva_rehearsal"),
                                  allow_inexact=os.environ.get("KPI_EVAL_ALLOW_INEXACT") == "1")
    return PlaneStateProvider(plane)
