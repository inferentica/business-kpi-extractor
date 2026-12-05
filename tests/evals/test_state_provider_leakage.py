"""The local warm-state provider (closure review 2026-12-05): nothing after the cutoff reaches a warm evaluation's starting
state, and what cannot be dated is masked or reported, never used. SYNTHETIC rows. The database test is local-only: it
needs a PostgreSQL server on this machine (KPI_STATE_TEST_PG=1) and creates and drops its own scratch database."""
from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from datetime import date

import pytest

from kpi_extractor.evals.state_provider import InexactState, LocalStateProvider, finalize, future_dates

CUT = date(2025, 6, 30)


def state(**over):
    base = {"spec": {"version": 3, "created_at": "2025-01-05T00:00:00Z", "owner_edited_at": "2025-02-01T00:00:00Z"},
            "values": [{"group_key": "seg", "kpi_key": "a", "fiscal_year": "2025", "fiscal_period": "Q1",
                        "period_end": "2025-03-31", "filed_at": "2025-04-30", "first_seen_at": "2025-04-30",
                        "value_since": "2025-04-30", "owner_decided_at": None}],
            "filings": [{"accession": "x", "filed_at": "2025-04-30", "period_end": "2025-03-31"}],
            "counts": {}}
    return {**base, **over}


def test_a_clean_state_is_marked_inexact_with_what_is_not_reconstructed():
    out = finalize(state(), CUT)
    assert out["exact"] is False and future_dates(out, CUT) == []
    assert {"not reconstructed: learnedRules", "not reconstructed: registry", "not reconstructed: curations"} <= set(out["limitations"])


@pytest.mark.parametrize("section, field, value", [
    ("values", "value_since", "2025-08-01"), ("values", "period_end", "2025-09-30"), ("values", "filed_at", "2025-07-15"),
    ("values", "first_seen_at", "2025-07-02"), ("values", "owner_decided_at", "2025-12-01"),
    ("filings", "filed_at", "2025-07-01"), ("spec", "created_at", "2025-07-01"),
])
def test_any_date_after_the_cutoff_is_refused(section, field, value):
    s = state()
    row = s[section] if section == "spec" else s[section][0]
    row[field] = value
    with pytest.raises(InexactState, match="dates after the cutoff"):
        finalize(s, CUT)


def test_a_spec_edited_after_the_cutoff_is_refused_unless_inexact_is_allowed():
    s = state(spec={"version": 3, "created_at": "2025-01-05T00:00:00Z", "owner_edited_at": "2025-09-01T00:00:00Z"})
    with pytest.raises(InexactState, match="edited 2025-09-01"):
        finalize(s, CUT)
    out = finalize(s, CUT, allow_inexact=True)
    assert out["spec"]["owner_edited_at"] is None and any("edited 2025-09-01" in x for x in out["limitations"])


def test_masked_and_omitted_rows_are_reported():
    out = finalize(state(counts={"rejected_after_cutoff": 2, "status_masked": 3, "decisions_masked": 1}), CUT)
    text = " ".join(out["limitations"])
    assert "2 values rejected after the cutoff" in text and "3 values changed" in text and "1 owner decisions" in text


# ---------------------------------------------------------------------------------------------------------------------
# Local-only: the provider's SQL against a scratch database on this machine.

_SCHEMA = """
create table public.companies (company_id text primary key, cik int);
create table public.business_kpi_specs (symbol text, version int, status text, groups jsonb, source_accession text, model text,
  created_at timestamptz, names jsonb, owner_edited_at timestamptz, company_id text, left_out jsonb, checks jsonb, sources jsonb);
create table public.business_kpi_values (symbol text, group_key text, kpi_key text, fiscal_year text, fiscal_period text,
  period_end date, group_label text, kpi_label text, unit text, value numeric, currency text, method text, validation_status text,
  source_accession text, filed_at timestamptz, locator jsonb, updated_at timestamptz, owner_decision text,
  owner_decided_at timestamptz, company_id text, first_seen_at timestamptz, value_since timestamptz);
create table public.business_kpi_filings (accession text, filed_at timestamptz, period_end date, status text, spec_version int,
  value_count int, attempts int, notes text, source_url text, processed_at timestamptz, company_id text, registrant_name text);
insert into public.companies values ('co_leak', 1);
insert into public.business_kpi_specs (symbol, version, created_at, owner_edited_at, company_id, groups) values
  ('LEAK', 1, '2025-01-01', null, 'co_leak', '{"v": 1}'), ('LEAK', 2, '2025-03-01', '2025-04-01', 'co_leak', '{"v": 2}'),
  ('LEAK', 3, '2025-09-01', null, 'co_leak', '{"v": 3}');
insert into public.business_kpi_values (symbol, group_key, kpi_key, fiscal_year, fiscal_period, period_end, value, validation_status,
  filed_at, updated_at, owner_decision, owner_decided_at, company_id, first_seen_at, value_since) values
  -- known at the cutoff, unchanged since
  ('LEAK', 'seg', 'a', '2025', 'Q1', '2025-03-31', 10, 'validated', '2025-04-30', '2025-04-30', null, null, 'co_leak', '2025-04-30', '2025-04-30'),
  -- the next quarter, filed after the cutoff
  ('LEAK', 'seg', 'a', '2025', 'Q2', '2025-06-30', 11, 'validated', '2025-07-30', '2025-07-30', null, null, 'co_leak', '2025-07-30', '2025-07-30'),
  -- restated after the cutoff: its current value is later information
  ('LEAK', 'seg', 'b', '2025', 'Q1', '2025-03-31', 7, 'validated', '2025-04-30', '2025-08-15', null, null, 'co_leak', '2025-04-30', '2025-08-15'),
  -- an owner decision and a status change after the cutoff: the row stays, both masked
  ('LEAK', 'seg', 'c', '2025', 'Q1', '2025-03-31', 5, 'validated', '2025-04-30', '2025-10-01', 'confirm', '2025-10-01', 'co_leak', '2025-04-30', '2025-04-30'),
  -- rejected after the cutoff: left out and counted
  ('LEAK', 'seg', 'd', '2025', 'Q1', '2025-03-31', 3, 'rejected', '2025-04-30', '2025-11-01', null, null, 'co_leak', '2025-04-30', '2025-04-30');
insert into public.business_kpi_filings values
  ('A1', '2025-04-30', '2025-03-31', 'done', 2, 4, 1, null, null, '2025-05-01', 'co_leak', 'Leak'),
  ('A2', '2025-04-30', '2025-03-31', 'done', 3, 9, 2, 'later', null, '2025-09-02', 'co_leak', 'Leak'),
  ('A3', '2025-07-30', '2025-06-30', 'done', 3, 4, 1, null, null, '2025-07-31', 'co_leak', 'Leak');
"""


@pytest.fixture
def scratch():
    if os.environ.get("KPI_STATE_TEST_PG") != "1" or not shutil.which("psql"):
        pytest.skip("local-only: set KPI_STATE_TEST_PG=1 with a PostgreSQL server on 127.0.0.1:54329")
    name = f"kpi_state_leak_{uuid.uuid4().hex[:8]}"
    conn = ["-h", "127.0.0.1", "-p", "54329", "-U", "postgres", "-X", "-q", "-v", "ON_ERROR_STOP=1"]
    subprocess.run(["psql", *conn, "-d", "postgres", "-c", f"create database {name}"], check=True)
    try:
        subprocess.run(["psql", *conn, "-d", name], input=_SCHEMA, text=True, check=True, capture_output=True)
        yield name
    finally:
        subprocess.run(["psql", *conn, "-d", "postgres", "-c", f"drop database {name}"], check=True)


def test_local_provider_rebuilds_the_cutoff_without_later_information(scratch):
    provider = LocalStateProvider(CUT, database=scratch)
    with pytest.raises(InexactState, match="spec version 2 was edited 2025-04-01"):
        # version 2 (created by the cutoff) carries an edit of 2025-04-01: before the cutoff, so allowed. The refusal here
        # is for a cutoff between creation and edit.
        LocalStateProvider(date(2025, 3, 15), database=scratch).state("LEAK")
    got = provider.state("LEAK")
    assert got["spec"]["version"] == 2 and got["spec"]["groups"] == {"v": 2}        # version 3 is later
    values = {(v["kpi_key"], v["fiscal_period"]): v for v in got["values"]}
    assert set(values) == {("a", "Q1"), ("c", "Q1")}      # Q2 filed later; b restated later; d rejected later
    assert values[("c", "Q1")]["owner_decision"] is None and values[("c", "Q1")]["validation_status"] is None
    filings = {f["accession"]: f for f in got["filings"]}
    assert set(filings) == {"A1", "A2"} and filings["A2"]["status"] is None and filings["A2"]["value_count"] is None
    assert filings["A1"]["status"] == "done"
    assert future_dates(got, CUT) == []
    text = " ".join(got["limitations"])
    assert "1 values rejected after the cutoff" in text and "owner decisions taken after the cutoff are masked" in text
