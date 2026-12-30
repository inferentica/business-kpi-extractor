"""Offline Part H5 tests for Quotiva Shared SEC Acquisition integration and fail-closed direct-SEC controls."""
from __future__ import annotations

import copy
import gzip
import hashlib
import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from edgar import Filing

from kpi_extractor.ops import archive_backfill
from kpi_extractor.sources import sec, shared_sec
from kpi_extractor.sources.archive import Archive
from kpi_extractor.sources.shared_sec import (
    DirectSecBlockedError,
    SharedSecAccessError,
    SharedSecClient,
    SharedSecConfig,
    SharedSecError,
    SharedSecIntegrityError,
    SharedSecRequest,
    SharedSecResponse,
    SharedSecRetryExhaustedError,
    SharedSecUnavailableError,
)

SUBMISSION = """<SEC-DOCUMENT>0000320193-26-000026.txt : 20261101
<SEC-HEADER>0000320193-26-000026.hdr.sgml : 20261101
ACCESSION NUMBER:\t\t0000320193-26-000026
CONFORMED SUBMISSION TYPE:\t10-K
CONFORMED PERIOD OF REPORT:\t20260926
PUBLIC DOCUMENT COUNT:\t\t1
FILED AS OF DATE:\t\t20261101
</SEC-HEADER>
<DOCUMENT>
<TYPE>10-K
<SEQUENCE>1
<FILENAME>aapl-20260926.htm
<DESCRIPTION>10-K
<TEXT>
<html><body>Apple FY2026 Form 10-K</body></html>
</TEXT>
</DOCUMENT>
</SEC-DOCUMENT>
"""

CIK = 320193
ACCESSION = "0000320193-26-000026"
LISTING = json.loads((Path(__file__).parents[1] / "fixtures" / "sec_filing_list_aapl.json").read_text())
PAGE = "CIK0000320193-submissions-001.json"
NOW = datetime(2026, 11, 9, 15, 0, tzinfo=timezone.utc)
LIST_KEY = f"filings/{CIK}/submissions/CIK0000320193.json.gz"
PAGE_KEY = f"filings/{CIK}/submissions/{PAGE}.gz"


def _filing(cik: int = CIK, accession: str = ACCESSION) -> Filing:
    return Filing(cik=cik, company="Apple Inc.", form="10-K", filing_date="2026-11-01", accession_no=accession)


def _split_listing():
    listing = copy.deepcopy(LISTING)
    recent = listing["filings"]["recent"]
    page = {field: values[-3:] for field, values in recent.items()}
    for field in recent:
        recent[field] = recent[field][:-3]
    listing["filings"]["files"] = [{"name": PAGE, "filingCount": 3, "filingFrom": "2023-11-03", "filingTo": "2024-11-01"}]
    return listing, page


def _gz(payload: bytes) -> tuple[bytes, str, int]:
    return gzip.compress(payload), hashlib.sha256(payload).hexdigest(), len(payload)


def _archive(monkeypatch, stored: dict[str, bytes], written: dict[str, datetime] | None = None):
    links = {key: f"https://r2.example.test/{key}" for key in stored}
    times = {key: when.isoformat().replace("+00:00", "Z") for key, when in (written or {}).items()}

    class Control:
        def call(self, operation, **payload):
            assert operation == "archive_list"
            return {"files": links, "written": times}

    class Reply:
        def __init__(self, body: bytes):
            self.body = body

        def read(self) -> bytes:
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    by_link = {links[key]: body for key, body in stored.items()}
    monkeypatch.setattr("kpi_extractor.sources.archive.urllib.request.urlopen", lambda link, timeout=0: Reply(by_link[link]))
    return Archive(Control(), "AAPL", CIK, log=lambda *_: None)


def _forbid_direct_sec(monkeypatch, filing: Filing | None = None):
    def refuse(*args, **kwargs):
        raise AssertionError("Direct SEC fetch was attempted")

    monkeypatch.setattr(sec.httpx, "get", refuse)
    monkeypatch.setattr(archive_backfill.httpx, "get", refuse)
    monkeypatch.setattr(sec, "Company", refuse)
    monkeypatch.setattr(archive_backfill, "Company", refuse)
    if filing is not None:
        def held(self):
            if self._sgml is None:
                raise AssertionError("Direct edgartools sgml() SEC fetch was attempted")
            return self._sgml

        monkeypatch.setattr(type(filing), "sgml", held)


def _enable_shared_env(monkeypatch, *, with_cf_access: bool = False):
    monkeypatch.setenv("QUOTIVA_SHARED_SEC_URL", "https://sec-ingest-internal.quotiva.co")
    monkeypatch.setenv("SEC_HISTORICAL_SECRET", "hist-secret-test")
    monkeypatch.setenv("QUOTIVA_SHARED_SEC_GRANT_ID", "grant-core-01")
    if with_cf_access:
        monkeypatch.setenv("CF_ACCESS_CLIENT_ID", "cf-id-123")
        monkeypatch.setenv("CF_ACCESS_CLIENT_SECRET", "cf-secret-456")
    else:
        monkeypatch.delenv("CF_ACCESS_CLIENT_ID", raising=False)
        monkeypatch.delenv("CF_ACCESS_CLIENT_SECRET", raising=False)


def _json_response(status: int, payload: dict) -> SharedSecResponse:
    return SharedSecResponse(status=status, headers={"content-type": "application/json"}, body=json.dumps(payload).encode())


def _object_response(plain: bytes, r2_key: str) -> SharedSecResponse:
    gz, sha, size = _gz(plain)
    return SharedSecResponse(
        status=200,
        headers={
            "x-quotiva-sha256": sha,
            "x-quotiva-bytes": str(size),
            "x-quotiva-r2-key": r2_key,
            "x-quotiva-compression": "gzip",
        },
        body=gz,
    )


def _acquire_ok(plain: bytes, r2_key: str, cache_status: str = "miss") -> SharedSecResponse:
    _gz_bytes, sha, size = _gz(plain)
    return _json_response(200, {
        "request_id": "req-1",
        "execution_id": "exec-1",
        "grant_id": "grant-core-01",
        "r2_key": r2_key,
        "cache_status": cache_status,
        "sha256": sha,
        "bytes": size,
        "compression": "gzip",
        "r2_written": cache_status == "miss",
        "upstream_attempts": 1 if cache_status == "miss" else 0,
        "retries": 0,
        "production_deferrals": 0,
    })


# 1. R2 hit with 0 SEC requests (0 shared SEC requests, 0 direct SEC requests)
def test_r2_hit_uses_zero_sec_and_zero_shared_requests(monkeypatch):
    _enable_shared_env(monkeypatch)
    filing = _filing()
    _forbid_direct_sec(monkeypatch, filing)
    monkeypatch.setattr(shared_sec, "_default_transport", lambda req: pytest.fail(f"Unexpected shared SEC call: {req.url}"))

    listing, page = _split_listing()
    stored = {
        LIST_KEY: gzip.compress(json.dumps(listing).encode()),
        PAGE_KEY: gzip.compress(json.dumps(page).encode()),
        f"filings/{CIK}/raw/{ACCESSION}.txt.gz": gzip.compress(SUBMISSION.encode()),
    }
    written = {LIST_KEY: NOW - timedelta(minutes=10), PAGE_KEY: NOW - timedelta(days=1)}
    archive = _archive(monkeypatch, stored, written)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr("kpi_extractor.sources.archive.datetime", Clock)
    company = sec.SEC.open_company("AAPL", archive)
    assert company.profile.cik == CIK and archive.lists == 1

    sec.load_submission(filing, archive)
    assert filing._sgml.accession_number == ACCESSION
    assert archive.submissions == 1


# 2. Missing R2 resolved via mocked shared acquisition service (including older pages + CF Access headers)
def test_missing_r2_resolved_via_shared_acquisition_service(monkeypatch):
    _enable_shared_env(monkeypatch, with_cf_access=True)
    filing = _filing()
    _forbid_direct_sec(monkeypatch, filing)
    listing, page = _split_listing()
    listing_bytes = json.dumps(listing).encode()
    page_bytes = json.dumps(page).encode()
    sub_bytes = SUBMISSION.encode()
    seen: list[SharedSecRequest] = []

    def transport(req: SharedSecRequest) -> SharedSecResponse:
        seen.append(req)
        assert req.headers["x-sec-historical-secret"] == "hist-secret-test"
        assert req.headers["x-sec-historical-grant"] == "grant-core-01"
        assert req.headers["CF-Access-Client-Id"] == "cf-id-123"
        assert req.headers["CF-Access-Client-Secret"] == "cf-secret-456"
        if req.method == "POST":
            body = json.loads(req.body.decode())
            kind = body["resource"]["kind"]
            if kind == "submissions":
                return _acquire_ok(listing_bytes, LIST_KEY)
            if kind == "submissions_page":
                assert body["resource"]["page"] == PAGE
                return _acquire_ok(page_bytes, PAGE_KEY)
            if kind == "submission":
                assert body["resource"]["accession"] == ACCESSION
                return _acquire_ok(sub_bytes, f"filings/{CIK}/raw/{ACCESSION}.txt.gz")
        if req.method == "GET":
            if "kind=submissions_page" in req.url:
                return _object_response(page_bytes, PAGE_KEY)
            if "kind=submissions" in req.url:
                return _object_response(listing_bytes, LIST_KEY)
            if "kind=submission" in req.url:
                return _object_response(sub_bytes, f"filings/{CIK}/raw/{ACCESSION}.txt.gz")
        raise AssertionError(f"Unexpected request: {req.method} {req.url}")

    monkeypatch.setattr(shared_sec, "_default_transport", transport)
    empty_archive = _archive(monkeypatch, {})

    company = sec.SEC.open_company("AAPL", empty_archive)
    assert company.profile.cik == CIK and company.profile.name == "Apple Inc."

    sec.load_submission(filing, empty_archive)
    assert filing._sgml.accession_number == ACCESSION
    assert [a.document for a in filing._sgml.attachments] == ["aapl-20260926.htm"]
    assert len(seen) == 6  # acquire+object for submissions, submissions_page, submission


# 3. Shared acquisition unavailable (503 disabled / unreachable -> fail closed, zero direct SEC fallback)
@pytest.mark.parametrize("status,error_code", [(503, "historical_acquisition_disabled"), (503, "service_unavailable")])
def test_shared_acquisition_unavailable_fails_closed_without_direct_sec(monkeypatch, status, error_code):
    _enable_shared_env(monkeypatch)
    filing = _filing()
    _forbid_direct_sec(monkeypatch, filing)
    monkeypatch.setattr(shared_sec, "_default_transport", lambda req: _json_response(status, {"error": error_code}))

    with pytest.raises(SharedSecUnavailableError):
        sec.load_submission(filing, _archive(monkeypatch, {}))


# 4. Unauthorized source request, budget exceeded, partial CF Access, sec.gov URL, and 3xx redirect refusal
@pytest.mark.parametrize("status,error_code", [(401, "unauthorized"), (403, "grant_scope_denied"), (429, "attempt_budget_exceeded")])
def test_unauthorized_or_budget_refused_fails_closed_without_retry(monkeypatch, status, error_code):
    _enable_shared_env(monkeypatch)
    filing = _filing()
    _forbid_direct_sec(monkeypatch, filing)
    calls = []
    waits = []
    monkeypatch.setattr(shared_sec.time, "sleep", waits.append)

    def transport(req: SharedSecRequest) -> SharedSecResponse:
        calls.append(req)
        return _json_response(status, {"error": error_code})

    monkeypatch.setattr(shared_sec, "_default_transport", transport)
    with pytest.raises(SharedSecAccessError):
        sec.load_submission(filing, _archive(monkeypatch, {}))
    assert len(calls) == 1 and waits == []


def test_shared_config_rejects_sec_gov_host_and_partial_cf_access_and_redirects():
    with pytest.raises(SharedSecAccessError, match="sec.gov"):
        SharedSecConfig(base_url="https://www.sec.gov", grant_id="g", secret="s")
    with pytest.raises(SharedSecAccessError, match="CF_ACCESS"):
        SharedSecConfig(base_url="https://sec-ingest-internal.quotiva.co", grant_id="g", secret="s", cf_access_client_id="only-id")
    with pytest.raises(SharedSecAccessError, match="https://"):
        SharedSecConfig(base_url="http://sec-ingest-internal.quotiva.co", grant_id="g", secret="s")

    cfg = SharedSecConfig(base_url="https://sec-ingest-internal.quotiva.co", grant_id="g", secret="s")
    client = SharedSecClient(
        cfg,
        transport=lambda req: SharedSecResponse(status=302, headers={"location": "https://www.sec.gov/"}, body=b""),
    )
    with pytest.raises(SharedSecError, match="redirect"):
        client.acquire(CIK, {"kind": "submission", "accession": ACCESSION})


def test_shared_object_sha256_mismatch_fails_closed():
    cfg = SharedSecConfig(base_url="https://sec-ingest-internal.quotiva.co", grant_id="g", secret="s")
    plain = SUBMISSION.encode()
    gz = gzip.compress(plain)
    client = SharedSecClient(
        cfg,
        transport=lambda req: SharedSecResponse(
            status=200,
            headers={
                "x-quotiva-sha256": "0" * 64,
                "x-quotiva-bytes": str(len(plain)),
                "x-quotiva-compression": "gzip",
            },
            body=gz,
        ),
    )
    with pytest.raises(SharedSecIntegrityError, match="SHA-256"):
        client.fetch_object(CIK, kind="submission", accession=ACCESSION)


# 5. Retry/backoff through shared acquisition (deferral, lease_lost, concurrency limit, timeout, and exhaustion)
def test_retry_and_backoff_through_shared_acquisition(monkeypatch):
    cfg = SharedSecConfig(base_url="https://sec-ingest-internal.quotiva.co", grant_id="g", secret="s", max_retries=5, default_backoff_seconds=1.5)
    plain = SUBMISSION.encode()
    replies: list[SharedSecResponse | Exception] = [
        _json_response(503, {"error": "deferred_production_priority", "retry_after_ms": 500}),
        _json_response(409, {"error": "acquisition_in_progress", "retry_after_ms": 750}),
        _json_response(409, {"error": "lease_lost", "retry_after_ms": 250}),
        _json_response(429, {"error": "grant_concurrency_limit", "retry_after_ms": 1000}),
        TimeoutError("slow"),
        _acquire_ok(plain, f"filings/{CIK}/raw/{ACCESSION}.txt.gz"),
    ]
    waits: list[float] = []

    def transport(req: SharedSecRequest) -> SharedSecResponse:
        nxt = replies.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    client = SharedSecClient(cfg, transport=transport, sleep=waits.append)
    outcome = client.acquire(CIK, {"kind": "submission", "accession": ACCESSION})
    assert outcome.deferrals_waited == 1
    assert waits == [0.5, 0.75, 0.25, 1.0, 1.5]


def test_retry_exhausted_fails_closed():
    cfg = SharedSecConfig(base_url="https://sec-ingest-internal.quotiva.co", grant_id="g", secret="s", max_retries=2)
    waits: list[float] = []
    client = SharedSecClient(
        cfg,
        transport=lambda req: _json_response(503, {"error": "deferred_production_priority", "retry_after_ms": 100}),
        sleep=waits.append,
    )
    with pytest.raises(SharedSecRetryExhaustedError):
        client.acquire(CIK, {"kind": "submission", "accession": ACCESSION})
    assert waits == [0.1, 0.1]


def test_default_retry_budget_rides_out_concurrency_burst_and_retries_upstream_502():
    cfg = SharedSecConfig(base_url="https://sec-ingest-internal.quotiva.co", grant_id="g", secret="s")
    assert cfg.max_retries >= 20
    plain = SUBMISSION.encode()
    replies = [
        *[_json_response(429, {"error": "grant_concurrency_limit", "retry_after_ms": 2000}) for _ in range(8)],
        _json_response(502, {"error": "upstream_fetch_failed"}),
        _json_response(504, {"error": "gateway_timeout"}),
        _acquire_ok(plain, f"filings/{CIK}/raw/{ACCESSION}.txt.gz"),
    ]
    waits: list[float] = []
    client = SharedSecClient(cfg, transport=lambda req: replies.pop(0), sleep=waits.append)
    outcome = client.acquire(CIK, {"kind": "submission", "accession": ACCESSION})
    assert outcome.cache_status == "miss" and len(waits) == 10

    exhausted_cfg = SharedSecConfig(base_url="https://sec-ingest-internal.quotiva.co", grant_id="g", secret="s", max_retries=1)
    exhausted = SharedSecClient(
        exhausted_cfg,
        transport=lambda req: _json_response(502, {"error": "upstream_fetch_failed"}),
        sleep=lambda _: None,
    )
    with pytest.raises(SharedSecRetryExhaustedError, match="upstream_fetch_failed"):
        exhausted.acquire(CIK, {"kind": "submission", "accession": ACCESSION})


# 6. No direct SEC fallback in integrated Quotiva mode (QUOTIVA_DISABLE_DIRECT_SEC=1 / QUOTIVA_SEC_MODE=shared_only)
@pytest.mark.parametrize("env_key,env_val", [("QUOTIVA_DISABLE_DIRECT_SEC", "1"), ("QUOTIVA_SEC_MODE", "shared_only")])
def test_integrated_quotiva_mode_blocks_all_direct_sec_fallbacks(monkeypatch, env_key, env_val):
    monkeypatch.delenv("QUOTIVA_SHARED_SEC_URL", raising=False)
    monkeypatch.setenv(env_key, env_val)
    filing = _filing()
    _forbid_direct_sec(monkeypatch, filing)

    with pytest.raises(DirectSecBlockedError):
        sec.load_submission(filing)
    with pytest.raises(DirectSecBlockedError):
        sec.company_profile("AAPL")
    with pytest.raises(DirectSecBlockedError):
        sec.earlier_filer(CIK)

    # period_of_report index fallback is also blocked when submission header has no period
    no_period_filing = _filing()
    sec._hold_submission(no_period_filing, SUBMISSION.replace("CONFORMED PERIOD OF REPORT:\t20260926\n", ""))
    with pytest.raises(DirectSecBlockedError):
        sec.period_of_report(no_period_filing)

    # statements listing.filing_for is also blocked
    import sys
    sys.path.insert(0, str(Path(__file__).parents[2] / "statements"))
    from statement_extractor.sources.listing import filing_for

    with pytest.raises(DirectSecBlockedError):
        filing_for(ACCESSION)


# 7. Existing extraction input compatibility when shared SEC env vars are unset
def test_backward_compatibility_when_shared_sec_is_unset(monkeypatch):
    for var in ("QUOTIVA_SHARED_SEC_URL", "QUOTIVA_DISABLE_DIRECT_SEC", "QUOTIVA_SEC_MODE"):
        monkeypatch.delenv(var, raising=False)
    assert shared_sec.shared_sec_configured() is False
    assert shared_sec.direct_sec_disabled() is False
    shared_sec.require_direct_sec_allowed("compat_check")

    filing = _filing()
    called = []

    def sgml(self):
        if self._sgml is None:
            called.append("direct")
            sec._hold_submission(self, SUBMISSION)
        return self._sgml

    monkeypatch.setattr(type(filing), "sgml", sgml)
    sec.load_submission(filing)
    assert called == ["direct"] and filing._sgml.accession_number == ACCESSION


# 8. Archive backfill without direct SEC bypass (R2 hit -> 0 calls; R2 miss -> shared SEC; disabled -> DirectSecBlockedError)
def test_archive_backfill_uses_r2_then_shared_sec_with_zero_direct_sec_bypass(monkeypatch):
    _enable_shared_env(monkeypatch)
    filing = _filing()
    _forbid_direct_sec(monkeypatch, filing)
    pacer = archive_backfill.Pacer(100, sleep=lambda *_: None)

    # 8a. R2 hit: 0 shared SEC calls, 0 direct SEC calls
    monkeypatch.setattr(shared_sec, "_default_transport", lambda req: pytest.fail("Should not call shared SEC on R2 hit"))
    r2_hit_archive = _archive(monkeypatch, {f"filings/{CIK}/raw/{ACCESSION}.txt.gz": gzip.compress(SUBMISSION.encode())})
    archive_backfill.hold_submission(filing, pacer, r2_hit_archive)
    assert filing._sgml.accession_number == ACCESSION

    # 8b. R2 miss: resolves both edgar_filings and hold_submission through mocked shared SEC service
    listing, page = _split_listing()
    listing_bytes, page_bytes, sub_bytes = json.dumps(listing).encode(), json.dumps(page).encode(), SUBMISSION.encode()

    def transport(req: SharedSecRequest) -> SharedSecResponse:
        if req.method == "POST":
            kind = json.loads(req.body.decode())["resource"]["kind"]
            if kind == "submissions":
                return _acquire_ok(listing_bytes, LIST_KEY)
            if kind == "submissions_page":
                return _acquire_ok(page_bytes, PAGE_KEY)
            return _acquire_ok(sub_bytes, f"filings/{CIK}/raw/{ACCESSION}.txt.gz")
        if "kind=submissions_page" in req.url:
            return _object_response(page_bytes, PAGE_KEY)
        if "kind=submissions" in req.url:
            return _object_response(listing_bytes, LIST_KEY)
        return _object_response(sub_bytes, f"filings/{CIK}/raw/{ACCESSION}.txt.gz")

    monkeypatch.setattr(shared_sec, "_default_transport", transport)
    name, filings_map = archive_backfill.edgar_filings(CIK)
    assert name == "Apple Inc." and ACCESSION in filings_map

    filing2 = _filing()
    archive_backfill.hold_submission(filing2, pacer, _archive(monkeypatch, {}))
    assert filing2._sgml.accession_number == ACCESSION

    # 8c. Fail-closed when direct SEC disabled and shared SEC unconfigured
    monkeypatch.delenv("QUOTIVA_SHARED_SEC_URL", raising=False)
    monkeypatch.setenv("QUOTIVA_DISABLE_DIRECT_SEC", "1")
    with pytest.raises(DirectSecBlockedError):
        archive_backfill.edgar_filings(CIK)
    with pytest.raises(DirectSecBlockedError):
        archive_backfill.hold_submission(_filing(), pacer, _archive(monkeypatch, {}))


# 9. Integrated workflow env wiring check (per-job verification)
@pytest.mark.parametrize("workflow", ["extract.yml", "evaluate.yml", "statements.yml"])
def test_integrated_workflows_wire_shared_sec_env_controls(workflow):
    path = Path(__file__).parents[2] / ".github" / "workflows" / workflow
    text = path.read_text()
    parsed = yaml.safe_load(text)
    assert isinstance(parsed, dict)
    required = (
        "QUOTIVA_SHARED_SEC_URL",
        "QUOTIVA_SHARED_SEC_GRANT_ID",
        "QUOTIVA_SEC_MODE",
        "QUOTIVA_DISABLE_DIRECT_SEC",
        "SEC_HISTORICAL_SECRET",
        "CF_ACCESS_CLIENT_ID",
        "CF_ACCESS_CLIENT_SECRET",
    )
    for key in required:
        assert key in text, f"{workflow} missing {key}"
    if workflow == "statements.yml":
        for job_name in ("read", "assist-pilot", "handcheck"):
            job_env = parsed["jobs"][job_name].get("env", {})
            for key in required:
                assert key in job_env, f"statements.yml job {job_name} missing {key}"


def test_statements_predecessors_and_symbol_cik_map_fail_closed(monkeypatch):
    """Hydrogen E closure: predecessor_companies and symbol-only company_profile honor shared SEC & fail-closed guards."""
    import sys

    sys.path.insert(0, str(Path(__file__).parents[2] / "statements"))
    from statement_extractor.sources.predecessors import predecessor_companies

    monkeypatch.setenv("QUOTIVA_DISABLE_DIRECT_SEC", "1")
    monkeypatch.delenv("QUOTIVA_SHARED_SEC_URL", raising=False)
    with pytest.raises(DirectSecBlockedError):
        predecessor_companies("EMBJ")

    # Symbol-to-CIK env map resolves company_profile("DOV") without direct SEC when shared SEC returns an entity
    from edgar.entity.submissions import create_entity_from_submissions_json

    monkeypatch.setenv("QUOTIVA_SYMBOL_CIK_MAP", json.dumps({"DOV": CIK}))
    listing, _ = _split_listing()
    entity = create_entity_from_submissions_json(listing, entity_type="company")
    monkeypatch.setattr("kpi_extractor.sources.sec.company_from_shared_sec", lambda c, *_: entity if c == CIK else None)
    profile, company = sec.company_profile("DOV")
    assert profile.symbol == "DOV"
    assert company is entity


# 10. Production-shaped runs: the Extract workflow's shared-only SEC routing, described explicitly (offline, dummy values)
def _production_env(monkeypatch):
    monkeypatch.setenv("QUOTIVA_SHARED_SEC_URL", "https://shared-sec.invalid")
    monkeypatch.setenv("QUOTIVA_SHARED_SEC_GRANT_ID", "grant-dummy")
    monkeypatch.setenv("QUOTIVA_SEC_MODE", "shared_only")
    monkeypatch.setenv("QUOTIVA_DISABLE_DIRECT_SEC", "1")
    monkeypatch.setenv("SEC_HISTORICAL_SECRET", "secret-dummy")
    monkeypatch.setenv("CF_ACCESS_CLIENT_ID", "cf-id-dummy")
    monkeypatch.setenv("CF_ACCESS_CLIENT_SECRET", "cf-secret-dummy")


def test_client_is_built_from_the_workflow_environment(monkeypatch):
    _production_env(monkeypatch)
    config = shared_sec.shared_sec_client_from_env().config
    assert (config.base_url, config.grant_id, config.secret) == ("https://shared-sec.invalid", "grant-dummy", "secret-dummy")
    assert (config.caller, config.purpose) == ("core", "extractor")
    assert (config.cf_access_client_id, config.cf_access_client_secret) == ("cf-id-dummy", "cf-secret-dummy")
    assert config.auth_headers()["CF-Access-Client-Id"] == "cf-id-dummy"
    assert "secret-dummy" not in repr(config)


def test_no_client_without_a_shared_sec_url(monkeypatch):
    _production_env(monkeypatch)
    monkeypatch.delenv("QUOTIVA_SHARED_SEC_URL")
    assert shared_sec.shared_sec_client_from_env() is None


@pytest.mark.parametrize("missing,message", [
    ("QUOTIVA_SHARED_SEC_GRANT_ID", "GRANT_ID"), ("SEC_HISTORICAL_SECRET", "SEC_HISTORICAL_SECRET"),
])
def test_incomplete_shared_config_fails_at_init_not_at_first_request(monkeypatch, missing, message):
    _production_env(monkeypatch)
    monkeypatch.setenv(missing, "  ")
    with pytest.raises(SharedSecAccessError, match=message):
        shared_sec.shared_sec_client_from_env()
    monkeypatch.delenv(missing)
    with pytest.raises(SharedSecAccessError, match=message):
        shared_sec.shared_sec_client_from_env()


def test_half_set_cloudflare_access_fails_at_init(monkeypatch):
    _production_env(monkeypatch)
    monkeypatch.delenv("CF_ACCESS_CLIENT_SECRET")
    with pytest.raises(SharedSecAccessError, match="CF_ACCESS"):
        shared_sec.shared_sec_client_from_env()


@pytest.mark.parametrize("env", [
    {"QUOTIVA_DISABLE_DIRECT_SEC": "1"}, {"QUOTIVA_SEC_MODE": "shared_only"},
    {"QUOTIVA_SHARED_SEC_URL": "https://shared-sec.invalid"},
])
def test_direct_sec_is_blocked_by_each_routing_setting(env):
    with pytest.raises(DirectSecBlockedError):
        shared_sec.require_direct_sec_allowed("test", env=env)
    assert shared_sec.require_direct_sec_allowed("test", env={}) is None


def test_unreachable_shared_service_is_an_error_and_never_falls_back_to_direct_sec(monkeypatch):
    _production_env(monkeypatch)
    filing = _filing()
    _forbid_direct_sec(monkeypatch, filing)

    def unreachable(*args, **kwargs):
        raise shared_sec.httpx.ConnectError("no route")

    monkeypatch.setattr(shared_sec.httpx, "request", unreachable)
    with pytest.raises(SharedSecUnavailableError):
        archive_backfill.hold_submission(filing, archive_backfill.Pacer(100, sleep=lambda *_: None), _archive(monkeypatch, {}))
    assert filing._sgml is None


class _BareFiling:
    """A filing as the archive backfill's tests and other callers build it: accession and form, no CIK."""

    def __init__(self):
        self.accession_no, self.form, self._sgml = ACCESSION, "10-K", None


def test_hold_submission_takes_the_filer_cik_from_its_caller(monkeypatch):
    _production_env(monkeypatch)
    sent = []

    def transport(req: SharedSecRequest) -> SharedSecResponse:
        sent.append(req)
        return _acquire_ok(SUBMISSION.encode(), "k") if req.method == "POST" else _object_response(SUBMISSION.encode(), "k")

    monkeypatch.setattr(shared_sec, "_default_transport", transport)
    held = []
    monkeypatch.setattr(sec, "_hold_submission", lambda filing, text: held.append(text))
    archive_backfill.hold_submission(_BareFiling(), archive_backfill.Pacer(100, sleep=lambda *_: None), cik=CIK)
    assert json.loads(sent[0].body)["cik"] == str(CIK) and f"cik={CIK}" in sent[1].url and held == [SUBMISSION]


def test_hold_submission_without_any_cik_is_a_clear_error_and_asks_no_one(monkeypatch):
    _production_env(monkeypatch)
    monkeypatch.setattr(shared_sec, "_default_transport", lambda req: pytest.fail("No request without a filer"))
    with pytest.raises(SharedSecError, match="CIK"):
        archive_backfill.hold_submission(_BareFiling(), archive_backfill.Pacer(100, sleep=lambda *_: None))


def test_a_shared_answer_that_does_not_name_the_accession_is_rejected_and_nothing_is_held(monkeypatch):
    _production_env(monkeypatch)
    page = b"<html>Request Rate Threshold Exceeded</html>"
    monkeypatch.setattr(
        shared_sec, "_default_transport",
        lambda req: _acquire_ok(page, "k") if req.method == "POST" else _object_response(page, "k"),
    )
    held = []
    monkeypatch.setattr(sec, "_hold_submission", lambda filing, text: held.append(text))
    filing = _filing()
    _forbid_direct_sec(monkeypatch, filing)
    with pytest.raises(archive_backfill.SECHTMLResponseError):
        archive_backfill.hold_submission(filing, archive_backfill.Pacer(100, sleep=lambda *_: None))
    assert held == [] and filing._sgml is None


# 11. Older submissions pages wholly before the covered years are never asked for (TSMC 2026-12-10), and an
# integrity refusal names the Worker's reason and object.
def test_an_older_page_before_the_covered_years_is_not_requested(monkeypatch):
    _enable_shared_env(monkeypatch)
    listing, _ = _split_listing()
    listing["filings"]["files"] = [{"name": PAGE, "filingCount": 3, "filingFrom": "1998-02-11", "filingTo": "2013-12-31"}]
    listing_bytes = json.dumps(listing).encode()
    kinds: list[str] = []

    def transport(req: SharedSecRequest) -> SharedSecResponse:
        if req.method == "POST":
            kind = json.loads(req.body.decode())["resource"]["kind"]
            kinds.append(kind)
            assert kind == "submissions", "an older page before the covered years was requested"
            return _acquire_ok(listing_bytes, LIST_KEY)
        return _object_response(listing_bytes, LIST_KEY)

    client = shared_sec.shared_sec_client_from_env(transport=transport, sleep=lambda _: None)
    data = client.fetch_submissions_json(CIK, older_pages_from=sec.METRICS_OLDER_PAGES_FROM)
    assert kinds == ["submissions"] and data["filings"]["files"] == []


def test_without_a_floor_every_older_page_is_still_read(monkeypatch):
    """Statements read from 2009: callers that give no floor keep every page, however old."""
    _enable_shared_env(monkeypatch)
    listing, page = _split_listing()
    listing["filings"]["files"][0]["filingTo"] = "2010-06-30"
    listing_bytes, page_bytes = json.dumps(listing).encode(), json.dumps(page).encode()
    kinds: list[str] = []

    def transport(req: SharedSecRequest) -> SharedSecResponse:
        if req.method == "POST":
            kind = json.loads(req.body.decode())["resource"]["kind"]
            kinds.append(kind)
            return _acquire_ok(page_bytes if kind == "submissions_page" else listing_bytes,
                               PAGE_KEY if kind == "submissions_page" else LIST_KEY)
        if "kind=submissions_page" in req.url:
            return _object_response(page_bytes, PAGE_KEY)
        return _object_response(listing_bytes, LIST_KEY)

    client = shared_sec.shared_sec_client_from_env(transport=transport, sleep=lambda _: None)
    data = client.fetch_submissions_json(CIK)
    assert kinds == ["submissions", "submissions_page"]
    assert len(data["filings"]["recent"]["accessionNumber"]) == len(LISTING["filings"]["recent"]["accessionNumber"])


def test_an_integrity_refusal_names_the_reason_and_object(monkeypatch):
    _enable_shared_env(monkeypatch)
    listing, _ = _split_listing()
    listing_bytes = json.dumps(listing).encode()

    def transport(req: SharedSecRequest) -> SharedSecResponse:
        if req.method == "POST" and json.loads(req.body.decode())["resource"]["kind"] == "submissions_page":
            return _json_response(409, {"error": "invalid_cached_artifact", "reason": "missing_or_malformed_hash_metadata",
                                        "r2_key": PAGE_KEY})
        if req.method == "POST":
            return _acquire_ok(listing_bytes, LIST_KEY)
        return _object_response(listing_bytes, LIST_KEY)

    client = shared_sec.shared_sec_client_from_env(transport=transport, sleep=lambda _: None)
    with pytest.raises(shared_sec.SharedSecIntegrityError, match="missing_or_malformed_hash_metadata") as raised:
        client.fetch_submissions_json(CIK)
    assert PAGE_KEY in str(raised.value)
