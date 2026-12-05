"""One complete `SymbolPipeline.run()` for a local test (Quotiva V2 Phase 3 finalization: the gated registry stage inside
the real pipeline, not the flow driven directly). Run as its own process by the backend's pipeline_v2_symbol_test.ts:

    python tests/pipeline_v2/symbol_run.py --control-url http://127.0.0.1:PORT/ --run-id ID --symbol MTCH \
        --today 2026-08-10 --quarters 1

What is real: the whole `SymbolPipeline` (its `run()`, `_run` or `_run_owner`, OwnerRefresh under `NoAi`, the XBRL
readers, the store, the L5 step and the gated registry stage), the SEC source (`sources/sec.py`, edgartools: the
company and its filing list from the archived submissions JSON, each filing from its archived full submission) and the
filing archive client (`sources/archive.py`). The control plane is the backend's local test boundary
(quotiva-co/quotiva scripts/l5-local/control-server.ts, the real handler over a local test database), reached through
`PipelineControl` below: `LocalControlPlane` with the run's per-company V1 operations and the archive's added, `ai` and
`ocr` still refused.

Adapters, and only these: the archive's storage (a local directory instead of R2, served by the control server, staged
by the test from the cached public bytes), and two reads of `OfflineSec` (below) answered from that archive. SEC itself is never asked: every
non-loopback connection is refused in this process and reported (`network_refused`).

The last line of stdout is the JSON result."""
from __future__ import annotations

import argparse
import dataclasses
import json
import socket
import sys
import traceback
from datetime import date

from kpi_extractor.ops.control import LOCAL_OPERATIONS, ControlError, LocalControlPlane

# The run's per-company V1 operations (served by the real handler) and the archive's (served from a local directory).
PIPELINE_OPERATIONS = LOCAL_OPERATIONS + ("symbol_state", "store", "store_statements", "release", "archive_list",
                                          "archive_put")
REGISTRY_OPERATIONS = ("l5_registry", "l5_slots", "publish")
_LOOPBACK = ("127.0.0.1", "localhost", "::1")
network_refused: list[str] = []


def _guard_network() -> None:
    """Refuses every connection but to this machine (the local control plane and its archive links)."""
    original_getaddrinfo, original_connect = socket.getaddrinfo, socket.socket.connect

    def where() -> str:
        """The extractor's innermost frame that asked: what an attempt is reported with."""
        stack = traceback.extract_stack()
        ours = [f for f in stack if "/kpi_extractor/" in f.filename]
        theirs = [f for f in stack if "/site-packages/" in f.filename]
        name = lambda f: f"{f.filename.rsplit('/', 1)[-1]}:{f.lineno} {f.name}"  # noqa: E731
        return " > ".join(name(f) for f in ours[-2:] + theirs[:1]) or "?"

    def getaddrinfo(host, *args, **kwargs):
        if str(host) not in _LOOPBACK:
            network_refused.append(f"{host} from {where()}")
            raise OSError(f"offline test: no connection to {host}")
        return original_getaddrinfo(host, *args, **kwargs)

    def connect(self, address):
        host = address[0] if isinstance(address, tuple) else str(address)
        if self.family in (socket.AF_INET, socket.AF_INET6) and str(host) not in _LOOPBACK:
            network_refused.append(f"{host} from {where()}")
            raise OSError(f"offline test: no connection to {host}")
        return original_connect(self, address)

    socket.getaddrinfo = getaddrinfo
    socket.socket.connect = connect


def offline_source():
    """The SEC source with two reads answered from the archive, where edgartools would go to SEC although the archive
    holds the bytes (everything else is SecSource's own):
    - opening the company: `profile_of` checks the fiscal year end against the latest annual report's period of report,
      which edgartools reads from that report's full submission, downloaded from SEC (not through the archive); here
      that submission is loaded from the archive first (`load_submission`, as every other filing of the run);
    - `report_html`: edgartools' `Filing.html()` reads the primary document from the full submission, except when it
      starts with an XML declaration (Workiva's Inline XBRL: Match Group's 10-Qs); it then loads the filing's index page
      from SEC to find the primary document. Here that document is taken from the same archived full submission."""
    from kpi_extractor.sources import sec as sec_module
    from kpi_extractor.sources.archive import submission_document
    from kpi_extractor.sources.sec import SecSource, load_submission

    class OfflineSec(SecSource):
        def open_company(self, symbol: str, archive=None):
            original = sec_module._latest_annual_report

            def latest_from_archive(company):
                latest = original(company)
                if latest is not None and archive is not None:
                    load_submission(latest, archive)
                return latest
            sec_module._latest_annual_report = latest_from_archive
            try:
                return super().open_company(symbol, archive)
            finally:
                sec_module._latest_annual_report = original

        def report_html(self, ref, archive=None) -> str:
            load_submission(ref.filing, archive)
            text = ref.filing.sgml().html()
            if text and not text.lstrip().startswith("<?xml"):
                return text
            raw = archive.submission_bytes(ref.accession) if archive is not None else None
            document = submission_document(raw, ref.source_url.rsplit("/", 1)[-1]) if raw else None
            if document is None:
                return super().report_html(ref, archive)  # refused offline: reported as network_refused
            return document.decode("utf-8", errors="replace")

    return OfflineSec()


class PipelineControl(LocalControlPlane):
    """The local test boundary for a whole pipeline run: the registry flow's operations plus the run's per-company V1
    operations and the archive's. `ai` and `ocr` stay refused (LocalControlPlane), and are counted."""

    def __init__(self, url: str, run_id: str):
        super().__init__(url, run_id)
        self.ai_refused = 0

    def call(self, operation: str, timeout: float = 90, attempts: int = 1, **payload) -> dict:
        if operation not in PIPELINE_OPERATIONS:
            if operation in ("ai", "ocr"):
                self.ai_refused += 1
            raise ControlError(f"{operation} is not an operation of the local pipeline test")
        self.calls.append(operation)
        return super(LocalControlPlane, self).call(operation, timeout=timeout, attempts=attempts, **payload)

    def ai(self, *_args, **_kwargs) -> str:
        self.ai_refused += 1
        return super().ai()

    def ocr(self, *_args, **_kwargs) -> dict:
        self.ai_refused += 1
        return super().ocr()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--control-url", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--today", required=True)
    parser.add_argument("--quarters", type=int, default=1)
    args = parser.parse_args(argv)
    _guard_network()
    from kpi_extractor.pipeline import SymbolPipeline
    from kpi_extractor.sources.sec import configure_identity
    from kpi_extractor.steps.registry_stage import stage_enabled

    configure_identity()  # as the extractor's CLI does; SEC_USER_AGENT names the test client (nothing is sent)
    control = PipelineControl(args.control_url, args.run_id)
    lines: list[str] = []

    def log(line: str) -> None:
        lines.append(str(line))
        print(line, file=sys.stderr, flush=True)

    pipeline = SymbolPipeline(control, args.symbol, args.quarters, False, today=date.fromisoformat(args.today), log=log,
                              source=offline_source())
    result = pipeline.run()
    run_control = pipeline.control  # NoAi(control) on the owner-built path
    out = {
        "result": {key: value for key, value in dataclasses.asdict(result).items()
                   if isinstance(value, (int, float, str, bool, list, dict, type(None)))},
        "owner_path": bool(result.owner_locked),
        "run_control": type(run_control).__name__,
        "noai_refused": getattr(run_control, "refused", None),
        "ai_refused": control.ai_refused,
        "stage_enabled": stage_enabled(),
        "control_calls": control.calls,
        "registry_calls": [call for call in control.calls if call in REGISTRY_OPERATIONS],
        "registry_reports": getattr(pipeline, "registry_reports", None),
        "network_refused": sorted(set(network_refused)),
        "log": lines,
    }
    print(json.dumps(out, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
