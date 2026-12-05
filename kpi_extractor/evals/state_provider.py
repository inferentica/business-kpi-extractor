"""Where an evaluation's company state comes from, separate from its mode (owner, 2026-12-05).

Modes (`evaluate.EvalControl`): reader, cold, warm. Environments (this module):
- `PlaneStateProvider`: the control plane's `symbol_state` (production state; a production-connected evaluation run,
  authorized per run).
- `LocalStateProvider`: the retained private D-2 snapshot or an isolated rehearsal database on this machine, read-only,
  AS OF a historical cutoff: only what existed and was known by the cutoff (the active list version created by then;
  values first seen, filed, unchanged and owner-decided by then, for periods ended by then; filings filed by then). Nothing
  later can leak into a warm evaluation's starting state. It refuses any host but this machine and any database named like
  production. Rows a reader would need but D-2 cannot date stay out (conservative), never in.
The cutoff is also the run's `today` (SymbolPipeline), and an offline filing source must serve only filings filed by then.
"""
from __future__ import annotations

import json
import os
import subprocess
from datetime import date


class PlaneStateProvider:
    """The control plane's state (production)."""

    def __init__(self, plane):
        self.plane = plane

    def state(self, symbol: str) -> dict:
        return self.plane.call("symbol_state", symbol=symbol)


_SQL = """
with co as (select company_id, cik from public.companies where company_id = (
              select company_id from public.business_kpi_specs where upper(symbol) = upper(:'symbol') limit 1)),
spec as (select version, groups, names, owner_edited_at, left_out, checks, model, sources
           from public.business_kpi_specs s, co where s.company_id = co.company_id and s.created_at <= :'cutoff'::timestamptz
          order by s.version desc limit 1),
vals as (select v.group_key, v.kpi_key, v.fiscal_year, v.fiscal_period, v.period_end, v.value, v.unit, v.currency, v.method,
                v.validation_status, v.owner_decision, v.group_label, v.kpi_label, v.locator, v.source_accession, v.filed_at
           from public.business_kpi_values v, co
          where v.company_id = co.company_id and coalesce(v.validation_status, '') <> 'rejected'
            and v.period_end <= :'cutoff'::date and v.filed_at <= :'cutoff'::timestamptz
            and coalesce(v.first_seen_at, v.filed_at) <= :'cutoff'::timestamptz
            and coalesce(v.value_since, v.filed_at) <= :'cutoff'::timestamptz
            and (v.owner_decided_at is null or v.owner_decided_at <= :'cutoff'::timestamptz)),
fils as (select f.accession, f.status, f.spec_version, f.attempts, f.notes, f.source_url, f.period_end, f.value_count, f.registrant_name
           from public.business_kpi_filings f, co where f.company_id = co.company_id and f.filed_at <= :'cutoff'::timestamptz)
select json_build_object('cik', (select cik::text from co), 'spec', (select row_to_json(spec) from spec),
  'values', coalesce((select json_agg(vals) from vals), '[]'), 'filings', coalesce((select json_agg(fils) from fils), '[]'),
  'curations', '[]'::json, 'statements', '[]'::json, 'previousSpec', null, 'ownerRejected', '[]'::json, 'learnedRules', '[]'::json,
  'as_of', :'cutoff', 'source', 'local')
"""


class LocalStateProvider:
    """A warm evaluation's starting state from the local D-2 snapshot or rehearsal database, as of `cutoff`."""

    def __init__(self, cutoff: date, database: str = "quotiva_rehearsal", host: str = "127.0.0.1", port: str = "54329",
                 user: str = "postgres"):
        if host not in ("127.0.0.1", "localhost") and not host.startswith("/"):
            raise ValueError(f"refusing non-local host {host}")
        if "prod" in database.lower():
            raise ValueError(f"refusing database {database}")
        self.cutoff, self.database, self.host, self.port, self.user = cutoff, database, host, port, user

    def state(self, symbol: str) -> dict:
        out = subprocess.run(["psql", "-h", self.host, "-p", self.port, "-U", self.user, "-X", "-At", "-v", "ON_ERROR_STOP=1",
                              "-v", f"symbol={symbol}", "-v", f"cutoff={self.cutoff.isoformat()}", "-d", self.database],
                             input=_SQL, capture_output=True, text=True, check=True, env={**os.environ, "PGOPTIONS": "-c default_transaction_read_only=on"})
        return json.loads(out.stdout.strip())


def provider_from_env(plane) -> object:
    """`KPI_EVAL_STATE=local` (with `KPI_EVAL_CUTOFF=YYYY-MM-DD`, optional `KPI_EVAL_STATE_DB`) or the control plane."""
    if os.environ.get("KPI_EVAL_STATE") == "local":
        cutoff = os.environ.get("KPI_EVAL_CUTOFF")
        if not cutoff:
            raise ValueError("a local warm state needs KPI_EVAL_CUTOFF (no state without a historical cutoff)")
        return LocalStateProvider(date.fromisoformat(cutoff), os.environ.get("KPI_EVAL_STATE_DB", "quotiva_rehearsal"))
    return PlaneStateProvider(plane)
