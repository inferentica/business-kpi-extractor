"""Optional client and fail-closed policy for Quotiva's Shared SEC Acquisition Worker.

When `QUOTIVA_SHARED_SEC_URL` is configured, missing R2 archive artifacts are obtained through the authoritative
shared Worker (`/historical/v1/acquire` + `/historical/v1/object`) instead of direct `www.sec.gov`/`data.sec.gov`
fetches. When `QUOTIVA_DISABLE_DIRECT_SEC=1`, `QUOTIVA_SEC_MODE=shared_only`, or `QUOTIVA_SHARED_SEC_URL` is set,
direct SEC EDGAR fallbacks fail closed rather than silently bypassing global pacing.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import random
import re
import time
import urllib.parse
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Mapping

import httpx

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)
_SUBMISSIONS_PAGE_RE = re.compile(r"^CIK(\d{10})-submissions-(\d{3})\.json$")
_TRUTHY = frozenset({"1", "true", "yes", "on"})
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_RETRYABLE_409 = frozenset({"acquisition_in_progress", "lease_lost"})
_RETRYABLE_429 = frozenset({"grant_concurrency_limit", "global_concurrency_limit"})
_RETRYABLE_5XX = frozenset({502, 504})


class SharedSecError(RuntimeError):
    """Base error for Quotiva shared SEC acquisition and direct-SEC policy enforcement."""


class DirectSecBlockedError(SharedSecError):
    """Direct SEC EDGAR fetch blocked by fail-closed policy (`QUOTIVA_DISABLE_DIRECT_SEC` / `shared_only`)."""


class SharedSecAccessError(SharedSecError):
    """Fail-closed authentication, grant, scope, or budget refusal from the shared SEC service."""


class SharedSecUnavailableError(SharedSecError):
    """Shared SEC acquisition service is unavailable, disabled, or unreachable."""


class SharedSecRetryExhaustedError(SharedSecUnavailableError):
    """Bounded retries exhausted waiting for shared SEC deferral, lock, concurrency, or timeout."""


class SharedSecIntegrityError(SharedSecError):
    """SHA-256, byte-size, gzip, or canonical content verification failure."""


class SharedSecNotFoundError(SharedSecError):
    """Requested SEC source was not found through the shared SEC service (HTTP 404)."""


@dataclass(frozen=True)
class SharedSecRequest:
    method: str
    url: str
    headers: Mapping[str, str]
    body: bytes | None = None
    timeout_seconds: float = 120.0


@dataclass(frozen=True)
class SharedSecResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes

    def header(self, name: str) -> str | None:
        target = name.lower()
        for key, value in self.headers.items():
            if key.lower() == target:
                return value
        return None


@dataclass(frozen=True)
class AcquireOutcome:
    request_id: str
    execution_id: str
    grant_id: str
    r2_key: str
    cache_status: str
    sha256: str
    byte_size: int
    compression: str
    r2_written: bool
    upstream_attempts: int
    retries: int
    production_deferrals: int
    deferrals_waited: int = 0


def direct_sec_disabled(env: Mapping[str, str] | None = None) -> bool:
    """True when environment explicitly disables direct SEC EDGAR requests."""
    source = os.environ if env is None else env
    flag = str(source.get("QUOTIVA_DISABLE_DIRECT_SEC") or "").strip().lower()
    mode = str(source.get("QUOTIVA_SEC_MODE") or "").strip().lower()
    return flag in _TRUTHY or mode == "shared_only"


def shared_sec_configured(env: Mapping[str, str] | None = None) -> bool:
    """True when a Quotiva Shared SEC Acquisition Worker URL is configured."""
    source = os.environ if env is None else env
    return bool(str(source.get("QUOTIVA_SHARED_SEC_URL") or "").strip())


def require_direct_sec_allowed(operation: str, *, env: Mapping[str, str] | None = None) -> None:
    """Fail closed before any direct `sec.gov` fetch when shared-only or shared acquisition is active."""
    if direct_sec_disabled(env):
        raise DirectSecBlockedError(
            f"Direct SEC fetch blocked for {operation}: QUOTIVA_DISABLE_DIRECT_SEC / QUOTIVA_SEC_MODE=shared_only is set"
        )
    if shared_sec_configured(env):
        raise DirectSecBlockedError(
            f"Direct SEC fetch blocked for {operation}: QUOTIVA_SHARED_SEC_URL is configured (no direct SEC fallback)"
        )


def _validate_base_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if not host:
        raise SharedSecAccessError("QUOTIVA_SHARED_SEC_URL must include a valid host")
    if host == "sec.gov" or host.endswith(".sec.gov"):
        raise SharedSecAccessError("QUOTIVA_SHARED_SEC_URL must not point to sec.gov directly")
    if parsed.scheme != "https" and not (parsed.scheme == "http" and host in _LOCAL_HOSTS):
        raise SharedSecAccessError("QUOTIVA_SHARED_SEC_URL must use https://")
    return cleaned


def _default_transport(request: SharedSecRequest) -> SharedSecResponse:
    """Concrete httpx transport: never follows redirects, preventing silent redirect bypass to sec.gov."""
    try:
        response = httpx.request(
            request.method,
            request.url,
            headers=dict(request.headers),
            content=request.body,
            timeout=request.timeout_seconds,
            follow_redirects=False,
        )
    except httpx.TimeoutException as exc:
        raise TimeoutError(f"Shared SEC request timed out: {exc}") from exc
    except httpx.HTTPError as exc:
        raise SharedSecUnavailableError(f"Shared SEC service unreachable: {type(exc).__name__}") from exc
    return SharedSecResponse(
        status=response.status_code,
        headers=dict(response.headers),
        body=response.content,
    )


def _verify_gzip_payload(
    compressed_bytes: bytes,
    expected_sha256: str | None,
    expected_bytes: int | None,
    *,
    label: str,
) -> bytes:
    if not expected_sha256 or not _SHA256_RE.fullmatch(expected_sha256):
        raise SharedSecIntegrityError(f"Missing or malformed SHA-256 header for {label}")
    if expected_bytes is None or expected_bytes < 0:
        raise SharedSecIntegrityError(f"Missing or invalid uncompressed byte size for {label}")
    try:
        plain = gzip.decompress(compressed_bytes)
    except (OSError, EOFError, ValueError) as exc:
        raise SharedSecIntegrityError(f"Corrupted gzip stream for {label}") from exc
    if len(plain) != expected_bytes:
        raise SharedSecIntegrityError(
            f"Uncompressed byte size mismatch for {label}: expected {expected_bytes}, got {len(plain)}"
        )
    actual_sha = hashlib.sha256(plain).hexdigest()
    if actual_sha != expected_sha256.lower():
        raise SharedSecIntegrityError(
            f"SHA-256 mismatch for {label}: expected {expected_sha256.lower()}, got {actual_sha}"
        )
    return plain


@dataclass(frozen=True)
class SharedSecConfig:
    base_url: str
    grant_id: str
    secret: str
    caller: str = "core"
    purpose: str = "extractor"
    cf_access_client_id: str | None = None
    cf_access_client_secret: str | None = None
    max_retries: int = 20
    default_backoff_seconds: float = 2.0
    timeout_seconds: float = 120.0

    def __post_init__(self) -> None:
        _validate_base_url(self.base_url)
        if not self.grant_id.strip():
            raise SharedSecAccessError("QUOTIVA_SHARED_SEC_GRANT_ID is required when shared SEC is configured")
        if not self.secret.strip():
            raise SharedSecAccessError("SEC_HISTORICAL_SECRET is required when shared SEC is configured")
        if self.caller not in ("core", "intelligence"):
            raise SharedSecAccessError(f"Unsupported QUOTIVA_SHARED_SEC_CALLER: {self.caller!r}")
        if (self.cf_access_client_id is None) != (self.cf_access_client_secret is None):
            raise SharedSecAccessError("Both CF_ACCESS_CLIENT_ID and CF_ACCESS_CLIENT_SECRET must be set together")
        if self.max_retries < 0:
            raise ValueError("max_retries must be >= 0")

    def auth_headers(self) -> dict[str, str]:
        headers = {
            "x-sec-historical-secret": self.secret,
            "x-sec-historical-grant": self.grant_id,
        }
        if self.cf_access_client_id and self.cf_access_client_secret:
            headers["CF-Access-Client-Id"] = self.cf_access_client_id
            headers["CF-Access-Client-Secret"] = self.cf_access_client_secret
        return headers

    def __repr__(self) -> str:
        return (
            f"SharedSecConfig(base_url={self.base_url!r}, grant_id={self.grant_id!r}, "
            f"caller={self.caller!r}, purpose={self.purpose!r})"
        )


class SharedSecClient:
    """Minimal client for Quotiva's Shared SEC Acquisition Worker (`/historical/v1/*`)."""

    def __init__(
        self,
        config: SharedSecConfig,
        transport: Callable[[SharedSecRequest], SharedSecResponse] | None = None,
        *,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.config = config
        self._transport = _default_transport if transport is None else transport
        self._sleep = time.sleep if sleep is None else sleep
        self._jitter = sleep is None
        self._base = _validate_base_url(config.base_url)

    def acquire(
        self,
        cik: int,
        resource: Mapping[str, Any],
        *,
        request_id: str | None = None,
        require_fetched_after: str | None = None,
        max_age_seconds: float | None = None,
    ) -> AcquireOutcome:
        req_id = request_id or str(uuid.uuid4())
        payload: dict[str, Any] = {
            "request_id": req_id,
            "grant_id": self.config.grant_id,
            "caller": self.config.caller,
            "purpose": self.config.purpose,
            "cik": str(int(cik)),
            "resource": dict(resource),
        }
        if require_fetched_after is not None:
            payload["require_fetched_after"] = require_fetched_after
        if max_age_seconds is not None:
            payload["max_age_seconds"] = max_age_seconds

        url = f"{self._base}/historical/v1/acquire"
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = {"content-type": "application/json", **self.config.auth_headers()}
        deferrals_waited = 0

        for attempt in range(self.config.max_retries + 1):
            try:
                resp = self._transport(
                    SharedSecRequest(
                        method="POST",
                        url=url,
                        headers=headers,
                        body=body,
                        timeout_seconds=self.config.timeout_seconds,
                    )
                )
            except TimeoutError as exc:
                if attempt >= self.config.max_retries:
                    raise SharedSecRetryExhaustedError("Shared SEC acquire timed out after retries") from exc
                self._sleep(self.config.default_backoff_seconds)
                continue

            if 300 <= resp.status < 400:
                raise SharedSecError(f"Shared SEC acquire refused unexpected redirect (HTTP {resp.status})")

            parsed = _parse_json(resp.body)
            if resp.status == 200:
                sha = str(parsed.get("sha256") or "")
                size_raw = parsed.get("bytes")
                if not _SHA256_RE.fullmatch(sha) or not isinstance(size_raw, int) or size_raw < 0:
                    raise SharedSecIntegrityError("Shared SEC acquire response missing valid sha256/bytes")
                return AcquireOutcome(
                    request_id=str(parsed.get("request_id") or req_id),
                    execution_id=str(parsed.get("execution_id") or ""),
                    grant_id=str(parsed.get("grant_id") or self.config.grant_id),
                    r2_key=str(parsed.get("r2_key") or ""),
                    cache_status=str(parsed.get("cache_status") or "unknown"),
                    sha256=sha.lower(),
                    byte_size=size_raw,
                    compression=str(parsed.get("compression") or "gzip"),
                    r2_written=bool(parsed.get("r2_written", False)),
                    upstream_attempts=int(parsed.get("upstream_attempts", 0)),
                    retries=int(parsed.get("retries", 0)),
                    production_deferrals=int(parsed.get("production_deferrals", 0)),
                    deferrals_waited=deferrals_waited,
                )

            error_code = str(parsed.get("error") or "")
            if resp.status == 503 and error_code == "deferred_production_priority":
                if attempt >= self.config.max_retries:
                    raise SharedSecRetryExhaustedError("Exhausted retries waiting for production priority deferral")
                deferrals_waited += 1
                self._sleep(_retry_delay(parsed, self.config.default_backoff_seconds))
                continue

            if (
                (resp.status == 409 and error_code in _RETRYABLE_409)
                or (resp.status == 429 and error_code in _RETRYABLE_429)
                or resp.status in _RETRYABLE_5XX
            ):
                if attempt >= self.config.max_retries:
                    reason = error_code or f"HTTP {resp.status}"
                    raise SharedSecRetryExhaustedError(f"Exhausted retries waiting for {reason}")
                delay = _retry_delay(parsed, self.config.default_backoff_seconds)
                if self._jitter:
                    delay += random.uniform(0.0, 0.5)
                self._sleep(delay)
                continue

            if resp.status == 409 and error_code in ("invalid_cached_artifact", "canonical_content_conflict"):
                where = " ".join(str(part) for part in (parsed.get("reason"), parsed.get("r2_key")) if part)
                raise SharedSecIntegrityError(
                    f"Shared SEC cached artifact conflict/invalid ({error_code}{': ' + where if where else ''})")
            if resp.status in (401, 403, 429):
                raise SharedSecAccessError(f"Shared SEC acquisition refused (HTTP {resp.status}: {error_code or 'denied'})")
            if resp.status == 503:
                raise SharedSecUnavailableError(
                    f"Shared SEC acquisition unavailable (HTTP 503: {error_code or 'unavailable'})"
                )
            if resp.status == 404:
                raise SharedSecNotFoundError(f"Shared SEC resource not found (HTTP 404: {error_code or 'not_found'})")
            raise SharedSecError(f"Shared SEC acquisition failed (HTTP {resp.status}: {error_code or 'unknown'})")

        raise SharedSecRetryExhaustedError("Exhausted retries for shared SEC acquisition")

    def fetch_object(
        self,
        cik: int,
        *,
        kind: str,
        accession: str | None = None,
        page: str | None = None,
        filename: str | None = None,
        expected_sha256: str | None = None,
        expected_bytes: int | None = None,
    ) -> bytes:
        params: dict[str, str] = {"cik": str(int(cik)), "kind": kind}
        if accession is not None:
            params["accession"] = accession
        if page is not None:
            params["page"] = page
        if filename is not None:
            params["filename"] = filename
        url = f"{self._base}/historical/v1/object?{urllib.parse.urlencode(params)}"
        resp = self._transport(
            SharedSecRequest(
                method="GET",
                url=url,
                headers=self.config.auth_headers(),
                timeout_seconds=self.config.timeout_seconds,
            )
        )
        if 300 <= resp.status < 400:
            raise SharedSecError(f"Shared SEC object read refused unexpected redirect (HTTP {resp.status})")
        if resp.status in (401, 403):
            raise SharedSecAccessError(f"Shared SEC object read refused (HTTP {resp.status})")
        if resp.status == 503:
            raise SharedSecUnavailableError("Shared SEC object read unavailable (HTTP 503)")
        if resp.status == 404:
            raise SharedSecNotFoundError(f"Shared SEC object not found (HTTP 404, kind={kind})")
        if resp.status == 409:
            raise SharedSecIntegrityError(f"Shared SEC object invalid on server (HTTP 409, kind={kind})")
        if resp.status != 200:
            raise SharedSecError(f"Shared SEC object read failed (HTTP {resp.status})")

        hdr_sha = resp.header("x-quotiva-sha256")
        hdr_bytes_raw = resp.header("x-quotiva-bytes")
        hdr_compression = resp.header("x-quotiva-compression") or ""
        if hdr_compression != "gzip":
            raise SharedSecIntegrityError(f"Unexpected compression header: {hdr_compression!r}")
        hdr_bytes = int(hdr_bytes_raw) if hdr_bytes_raw and hdr_bytes_raw.isdigit() else None
        plain = _verify_gzip_payload(
            resp.body,
            hdr_sha,
            hdr_bytes,
            label=f"{kind}:{accession or page or filename or cik}",
        )
        if expected_sha256 is not None and hdr_sha is not None and hdr_sha.lower() != expected_sha256.lower():
            raise SharedSecIntegrityError("Shared SEC object SHA-256 disagrees with acquire response")
        if expected_bytes is not None and hdr_bytes is not None and hdr_bytes != expected_bytes:
            raise SharedSecIntegrityError("Shared SEC object byte size disagrees with acquire response")
        return plain

    def fetch_submission_text(self, cik: int, accession: str) -> str:
        outcome = self.acquire(cik, {"kind": "submission", "accession": accession})
        plain = self.fetch_object(
            cik,
            kind="submission",
            accession=accession,
            expected_sha256=outcome.sha256,
            expected_bytes=outcome.byte_size,
        )
        return plain.decode("utf-8", errors="replace")

    def fetch_submissions_json(
        self,
        cik: int,
        *,
        include_older_pages: bool = True,
        max_age_seconds: float | None = None,
        older_pages_from: str | None = None,
    ) -> dict[str, Any]:
        """A company's SEC filing list with its older pages folded in. `older_pages_from` (YYYY-MM-DD) leaves out
        older pages that end before that day: a caller that never reads such filings need not acquire them."""
        cik_10 = f"{int(cik):010d}"
        outcome = self.acquire(cik, {"kind": "submissions"}, max_age_seconds=max_age_seconds)
        plain = self.fetch_object(
            cik,
            kind="submissions",
            expected_sha256=outcome.sha256,
            expected_bytes=outcome.byte_size,
        )
        try:
            data = json.loads(plain.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SharedSecIntegrityError(f"Invalid submissions JSON for CIK {cik_10}") from exc
        if not isinstance(data, dict):
            raise SharedSecIntegrityError(f"Unexpected submissions payload type for CIK {cik_10}")
        if not include_older_pages:
            return data

        filings = data.get("filings") or {}
        recent = filings.get("recent")
        if not isinstance(recent, dict) or not isinstance(recent.get("accessionNumber"), list):
            return data
        for entry in filings.get("files") or []:
            page_name = entry.get("name") if isinstance(entry, dict) else None
            if not isinstance(page_name, str):
                continue
            match = _SUBMISSIONS_PAGE_RE.fullmatch(page_name)
            if not match or match.group(1) != cik_10:
                continue
            if older_pages_from and str(entry.get("filingTo") or "9999") < older_pages_from:
                continue  # wholly before the years the caller reads
            page_outcome = self.acquire(cik, {"kind": "submissions_page", "page": page_name})
            page_plain = self.fetch_object(
                cik,
                kind="submissions_page",
                page=page_name,
                expected_sha256=page_outcome.sha256,
                expected_bytes=page_outcome.byte_size,
            )
            older = json.loads(page_plain.decode("utf-8"))
            if not isinstance(older, dict) or not isinstance(older.get("accessionNumber"), list):
                raise SharedSecIntegrityError(f"Invalid submissions page {page_name}")
            count = len(older["accessionNumber"])
            for field, values in recent.items():
                column = older.get(field)
                values.extend(column if isinstance(column, list) and len(column) == count else [None] * count)
        filings["files"] = []
        return data


def _parse_json(body: bytes) -> dict[str, Any]:
    if not body:
        return {}
    try:
        raw = json.loads(body.decode("utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}


def _retry_delay(parsed: Mapping[str, Any], default: float) -> float:
    retry_ms = parsed.get("retry_after_ms")
    if isinstance(retry_ms, (int, float)):
        return max(0.0, float(retry_ms) / 1000.0)
    return default


def shared_sec_client_from_env(
    env: Mapping[str, str] | None = None,
    *,
    transport: Callable[[SharedSecRequest], SharedSecResponse] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> SharedSecClient | None:
    """Build a `SharedSecClient` from environment variables, or return None if unconfigured."""
    source = os.environ if env is None else env
    base_url = str(source.get("QUOTIVA_SHARED_SEC_URL") or "").strip()
    if not base_url:
        return None
    cf_id = str(source.get("CF_ACCESS_CLIENT_ID") or "").strip() or None
    cf_secret = str(source.get("CF_ACCESS_CLIENT_SECRET") or "").strip() or None
    config = SharedSecConfig(
        base_url=base_url,
        grant_id=str(source.get("QUOTIVA_SHARED_SEC_GRANT_ID") or "").strip(),
        secret=str(source.get("SEC_HISTORICAL_SECRET") or "").strip(),
        caller=str(source.get("QUOTIVA_SHARED_SEC_CALLER") or "core").strip() or "core",
        purpose=str(source.get("QUOTIVA_SHARED_SEC_PURPOSE") or "extractor").strip() or "extractor",
        cf_access_client_id=cf_id,
        cf_access_client_secret=cf_secret,
    )
    return SharedSecClient(config, transport=transport, sleep=sleep)
