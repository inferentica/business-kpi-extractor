"""The business-kpi-workflow Edge Function: run bookkeeping, storage and the DeepSeek proxy, signed in with GitHub OIDC."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

OIDC_AUDIENCE = "tradetracker-business-kpis"
_TOKEN_LIFETIME_SECONDS = 240
_RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504, 546}


class ControlError(RuntimeError):
    pass


class Reply(str):
    """An AI reply with the id of the call that produced it (logged with the reply and its prompt version), and how much
    of its prompt the provider's cache held (None when the control plane does not say)."""
    call_id: str | None = None
    cache_share: float | None = None

    def __new__(cls, text: str, call_id: str | None = None, cache_share: float | None = None):
        reply = super().__new__(cls, text)
        reply.call_id, reply.cache_share = call_id, cache_share
        return reply


def cache_share(response: dict) -> float | None:
    """The share of a call's prompt the cache held, from the control plane's reply."""
    hit, total = response.get("cacheHitTokens"), response.get("inputTokens")
    return None if hit is None or not total else float(hit) / float(total)


class ControlPlane:
    def __init__(self, url: str):
        self.url = url
        self.run_id: str | None = None
        self._token: tuple[str, float] | None = None

    def call(self, operation: str, timeout: float = 90, attempts: int = 5, **payload) -> dict:
        # Up to ~30 s of backoff: long enough to ride out a database or gateway blip (a Bad Gateway lasted ~15 s).
        body = {"operation": operation, **({"runId": self.run_id} if self.run_id else {}), **payload}
        data = json.dumps(body, default=str).encode()
        for attempt in range(1, attempts + 1):
            request = urllib.request.Request(self.url, data=data, method="POST", headers={
                "Authorization": f"Bearer {self._oidc_token()}", "Content-Type": "application/json",
            })
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    body = response.read() or b"{}"
                try:
                    return json.loads(body)
                except json.JSONDecodeError as error:
                    # The function stopped at its wall-clock limit after sending keep-alive spaces: a failed call.
                    if attempt == attempts:
                        raise ControlError(f"{operation} failed: reply cut off after {len(body)} bytes") from error
            except urllib.error.HTTPError as error:
                detail = error.read().decode(errors="replace")[:500]
                # The control plane checks the runner's token against GitHub's published keys; when fetching them times
                # out it answers 401 though the token is good (Philips and Grifols filings, 2026-11-06): asked again.
                transient = error.code == 401 and "timed out" in detail.lower()
                if (error.code not in _RETRYABLE_STATUS and not transient) or attempt == attempts:
                    raise ControlError(f"{operation} failed ({error.code}): {detail}") from error
            except (urllib.error.URLError, TimeoutError) as error:
                if attempt == attempts:
                    raise ControlError(f"{operation} failed: {error}") from error
            time.sleep(2 ** attempt)
        raise ControlError(f"{operation} failed")

    def ai(self, symbol: str, purpose: str, system: str, user: str, thinking: bool, model: str = "flash",
           prompt_version: str | None = None) -> str:
        model, thinking, effort = ai_profile(model, thinking)
        provider = ai_provider(thinking)
        # The reply streams keep-alive spaces before its JSON, so a long reasoning call outlasts the gateway's idle
        # limit; a failure after the first byte arrives as {"error": ...} and is retried once.
        for attempt in (1, 2):
            response = self.call("ai", timeout=390, attempts=2, symbol=symbol, purpose=purpose, model=model,
                                 system=system, user=user, thinking=thinking, **({"effort": effort} if effort else {}),
                                 **({"provider": provider} if provider != "deepseek" else {}),
                                 **({"promptVersion": prompt_version} if prompt_version else {}),
                                 # An evaluation reuses the reply logged for a prompt asked before, unless told to ask
                                 # again (the weekly run, so the model's own drift still shows).
                                 **({"fresh": True} if os.environ.get("KPI_FRESH_ANSWERS") == "1" else {}))
            if not response.get("error"):
                return Reply(str(response.get("content") or ""), response.get("callId"), cache_share(response))
            if attempt == 2:
                raise ControlError(f"ai failed: {str(response['error'])[:300]}")
            time.sleep(5)
        return ""

    def ocr(self, symbol: str, purpose: str, filename: str, data: bytes) -> dict:
        """DeepSeek's OCR of a page or document (text_recognition or rich_layout_recognition): its pages, each with
        its text and regions' boxes, the call's id, time and cost in yuan. Under test against the local OCR model."""
        import base64

        response = self.call("ocr", timeout=390, attempts=2, symbol=symbol, purpose=purpose, filename=filename,
                             file=base64.b64encode(data).decode())
        if response.get("error"):
            raise ControlError(f"ocr failed: {str(response['error'])[:300]}")
        return response

    def _oidc_token(self) -> str:
        if self._token and time.monotonic() < self._token[1]:
            return self._token[0]
        request_url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
        request_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
        if not request_url or not request_token:
            raise ControlError("GitHub OIDC is unavailable; run inside GitHub Actions with id-token: write")
        separator = "&" if "?" in request_url else "?"
        request = urllib.request.Request(
            f"{request_url}{separator}audience={urllib.parse.quote(OIDC_AUDIENCE)}",
            headers={"Authorization": f"Bearer {request_token}"},
        )
        # GitHub's token service has its own outages (a 503 failed a whole Evaluate run, 2026-11-07): asked again.
        for attempt in range(1, 5):
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    token = json.loads(response.read())["value"]
                break
            except urllib.error.HTTPError as error:
                if error.code not in _RETRYABLE_STATUS or attempt == 4:
                    raise ControlError(f"GitHub OIDC token failed ({error.code})") from error
            except (urllib.error.URLError, TimeoutError) as error:
                if attempt == 4:
                    raise ControlError(f"GitHub OIDC token failed: {error}") from error
            time.sleep(2 ** attempt)
        self._token = (token, time.monotonic() + _TOKEN_LIFETIME_SECONDS)
        return token


# How hard the reasoning calls think (KPI_AI_PROFILE). Every call is Flash: the first reading without reasoning, the second
# reading, reviews and naming with it. "flash-high" (DeepSeek's default effort) matched the former Pro reader on the
# golden set at half the cost (2026-10-26); "flash-max" reasons longer, "flash-max-all" reasons on every call;
# "flash-low" reasons less (DeepSeek offers low, high and max), tried for cost: reasoning tokens are most of a second read's.
# "qwen" sends every call to Qianwen (qwen3.8-flash) instead; "mixed" keeps DeepSeek's first reading and sends every
# reasoning call (the second reading, reviews, naming) to Qianwen, an independent second model (the 2026-11-11 test).
AI_PROFILES = ("flash-high", "flash-low", "flash-max", "flash-max-all", "qwen", "mixed")
_EFFORT = {"flash-max": "max", "flash-low": "low"}


def ai_provider(thinking: bool) -> str:
    """Which model answers a call under the configured profile: DeepSeek, or Qianwen under "qwen" and "mixed"."""
    profile = os.environ.get("KPI_AI_PROFILE", "flash-high")
    if profile == "qwen" or (profile == "mixed" and thinking):
        return "qwen"
    return "deepseek"


def ai_profile(model: str, thinking: bool) -> tuple[str, bool, str | None]:
    """The model, reasoning and effort a call is made with under the configured profile."""
    profile = os.environ.get("KPI_AI_PROFILE", "flash-high")
    if profile == "flash-max-all":
        return "flash", True, "max"
    return model, thinking, _EFFORT.get(profile, "high") if thinking else None


class DryRunControl:
    """Local development: reads SEC data and prints what would be stored; no AI, no writes."""

    run_id = "dry-run"

    def call(self, operation: str, **payload) -> dict:
        if operation == "start":
            return {"runId": self.run_id, "symbols": payload.get("symbols") or [], "quarters": payload.get("quarters", 20),
                    "forceRefresh": bool(payload.get("forceRefresh"))}
        if operation == "symbol_state":
            return {"spec": None, "filings": [], "values": []}
        if operation == "store":
            values = payload.get("values") or []
            print(f"[dry-run] store {payload.get('symbol')}: {len(values)} values, {len(payload.get('filings') or [])} filings")
            for value in values[:60]:
                print(f"    {value['fiscal_year']} {value['fiscal_period']} {value['group_label']} / {value['kpi_label']}"
                      f" = {value['value']:,.2f} {value.get('currency') or ''} [{value['method']}, {value['validation_status']}]")
            return {"stored": len(values)}
        return {}

    def ai(self, symbol: str, purpose: str, system: str, user: str, thinking: bool, model: str = "flash", **_trace) -> str:
        return ""


# --- the local test boundary (Quotiva V2 Phase 3 finalization §7.6) ---------------------------------------------------

LOCAL_TEST_FLAG = "QUOTIVA_LOCAL_TEST"
_LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]", "::1")
# What the registry flow asks of the control plane: the registry and slot reads, and publication. Nothing else.
LOCAL_OPERATIONS = ("l5_registry", "l5_slots", "publish")


def local_url(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    return parsed.scheme == "http" and (parsed.hostname or "") in tuple(h.strip("[]") for h in _LOCAL_HOSTS)


class LocalControlPlane(ControlPlane):
    """The control plane's local test boundary (quotiva-co/quotiva scripts/l5-local/control-server.ts: the real handler
    code over a local test PostgreSQL). For tests only: refused unless the URL is plain HTTP on this machine and
    QUOTIVA_LOCAL_TEST=on; it sends no GitHub token, asks no model and reads no OCR, and calls only the registry flow's
    operations. The production `ControlPlane` is unchanged."""

    def __init__(self, url: str, run_id: str, env=None):
        environment = os.environ if env is None else env
        if environment.get(LOCAL_TEST_FLAG) != "on":
            raise ControlError(f"the local control plane is a test boundary: set {LOCAL_TEST_FLAG}=on")
        if not local_url(url):
            raise ControlError(f"the local control plane runs on this machine only, not {url}")
        super().__init__(url)
        self.run_id = run_id
        self.calls: list[str] = []

    def call(self, operation: str, timeout: float = 90, attempts: int = 1, **payload) -> dict:
        if operation not in LOCAL_OPERATIONS:
            raise ControlError(f"{operation} is not an operation of the local registry flow")
        self.calls.append(operation)
        return super().call(operation, timeout=timeout, attempts=attempts, **payload)

    def ai(self, *_args, **_kwargs) -> str:
        raise ControlError("ai refused: the local registry flow never asks a model")

    def ocr(self, *_args, **_kwargs) -> dict:
        raise ControlError("ocr refused: the local registry flow never asks a model")

    def _oidc_token(self) -> str:
        return "local-test"
