"""Drives the automated pipeline's own reading code over real public filing bytes, offline, with L5 publication on and a
recording control plane, for acceptance and coverage runs (Phase 2 P2-05, A.1). Nothing here reads or writes a database,
calls an AI or fetches: the caller hands it the bytes it fetched (paced, into the shared source cache).

What is the pipeline's own code: `SymbolPipeline._read_report` (XBRL breakdowns, segment income) with
`steps/l5_evidence.AutomatedEvidence._l5_xbrl_records`, the stored-cell path `_l5_keep_exhibit` + `_l5_cell_records`, the
slot book (`_l5_start`, ops/slots.py) and `steps/publish.publish_readings` building each contract-v2 request.
What stands in:
- `LocalSource`: the filing's documents and XBRL parts from the bytes given (the SEC source would fetch the same files);
- `RecordingControl`: answers `l5_slots` and commits `publish` with synthetic IDs, as the backend control tests do;
  AI and OCR operations are refused (an acceptance run never asks a model);
- `DownloadCapture._capture`: registers the exact downloaded document bytes as capture `download`. The pipeline's own
  `_capture` knows only the R2 archive's raw submission (capture `archive`); an offline run has no archive and must not
  claim one. The bytes are still registered only when they decode to exactly the text the reader parsed.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from types import SimpleNamespace

from ..ops.control import ControlError
from ..pipeline import SymbolPipeline
from ..sources.archive import XBRL_PARTS, submission_document, xbrl_from_parts
from ..sources.base import FilingRef
from ..sources.capture import CapturedFiling, capture_part

_REFUSED = ("ai", "ocr")
_SUFFIX = {"schema": ".xsd", "label": "_lab.xml", "presentation": "_pre.xml", "calculation": "_cal.xml",
           "definition": "_def.xml", "instance": "_htm.xml"}


class RecordingControl:
    """The control plane as a run sees it, for an offline run: `l5_slots` answers the company's served slots (none by
    default), `publish` commits with synthetic event IDs, v1 writes are accepted and kept, AI and OCR are refused."""

    def __init__(self, company_id: str, cik: str, run_id: str, slots: list[dict] = (), basis_defaults: list[dict] = ()):
        self.run_id, self.calls, self.events = run_id, [], 0
        self.answer = {"slots": list(slots), "basis_defaults": list(basis_defaults), "company_id": company_id,
                       "companies": [{"company_id": company_id, "cik": str(cik)}]}

    def call(self, operation: str, **payload):
        self.calls.append((operation, payload))
        if operation == "l5_slots":
            return self.answer
        if operation in _REFUSED:
            raise ControlError(f"{operation} refused: an acceptance run never asks a model")
        if operation != "publish":
            return {}
        request = payload["request"]
        refs = {o["ref"]: f"obs_synthetic_{o['group_key']}_{o['kpi_key']}_{o['fiscal_year']}{o['fiscal_period']}"
                for o in request.get("observations", [])}
        events = []
        for event in request.get("events", []):
            self.events += 1
            events.append({"event_id": f"00000000-0000-4000-8000-{self.events:012d}", "index": len(events) + 1,
                           "type": event["type"], "observation_id": refs.get(event["observation"], event["observation"])})
        return {"result": {"outcome": "committed", "events": events, "observations": refs}}

    def ai(self, *args, **kwargs) -> str:
        raise ControlError("ai refused: an acceptance run never asks a model")

    def published(self) -> list[dict]:
        return [payload["request"] for operation, payload in self.calls if operation == "publish"]


@dataclass
class LocalSource:
    """A filing source over bytes already fetched: `documents` by URL (the exact bytes), `submissions` by accession (the
    full SGML submission, for the XBRL parts)."""
    documents: dict[str, bytes] = field(default_factory=dict)
    submissions: dict[str, bytes] = field(default_factory=dict)
    name: str = "sec"
    language: str = "en"
    url_prefixes: tuple[str, ...] = ("https://www.sec.gov/",)

    def xbrl_parts(self, ref: FilingRef) -> dict | None:
        raw = self.submissions.get(ref.accession)
        if raw is None:
            return None
        stem = ref.source_url.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        parts = {part: data.decode("utf-8", errors="replace") for part in XBRL_PARTS
                 if (data := submission_document(raw, stem + _SUFFIX[part])) is not None}
        if "instance" not in parts:
            return None
        summary = submission_document(raw, "FilingSummary.xml")
        return {"version": 1, "parts": parts, "period_of_report": str(ref.period_end) if ref.period_end else None,
                "sic": None, "filing_summary": summary.decode("utf-8", errors="replace") if summary else None}

    def tagged_facts(self, ref: FilingRef, archive=None):
        parts = self.xbrl_parts(ref)
        return xbrl_from_parts(parts) if parts else None

    def report_html(self, ref: FilingRef, archive=None) -> str:
        return self.documents[ref.source_url].decode("utf-8", errors="replace")

    def exhibit_html(self, exhibit) -> str | None:
        raw = self.documents.get(exhibit.url)
        return raw.decode("utf-8", errors="replace") if raw is not None else None


class DownloadCapture:
    """The pipeline's `_capture` for an offline run (see the module): capture `download` of the exact bytes fetched."""

    def _capture(self, ref: FilingRef, text: str | None, prefix: str, document: str, document_type: str, url: str) -> None:
        if self._l5_company is None or not text or not isinstance(text, str):
            return
        raw = self.source.documents.get(url)
        if raw is None:
            return
        company_id, cik = self._l5_company
        part = capture_part(raw, prefix=prefix, ref=ref, company_id=company_id, cik=cik, document=document,
                            document_type=document_type, url=url, capture="download", text_read=text)
        if part is not None:
            self.__dict__.setdefault("_captured", {}).setdefault(ref.accession, CapturedFiling()).parts[prefix] = part


class AcceptancePipeline(DownloadCapture, SymbolPipeline):
    """The automated pipeline with download capture; everything else is the pipeline's own code."""


@contextmanager
def publication_on():
    """L5_PUBLISH_ENABLED for the duration (the pipeline reads it from the environment), then as it was."""
    before = os.environ.get("L5_PUBLISH_ENABLED")
    os.environ["L5_PUBLISH_ENABLED"] = "true"
    try:
        yield
    finally:
        if before is None:
            os.environ.pop("L5_PUBLISH_ENABLED", None)
        else:
            os.environ["L5_PUBLISH_ENABLED"] = before


def pipeline_for(source: LocalSource, control: RecordingControl, *, symbol: str, company_id: str, cik: str,
                 fiscal_year_end: str, offset: int = 0, today: date | None = None, values: list[dict] = (),
                 log=lambda *_: None) -> AcceptancePipeline:
    """A pipeline ready to read (publication must be on: see `publication_on`): the company's profile, its year
    naming, its stored values, and the log's slots read once as a run does."""
    pipeline = AcceptancePipeline(control, symbol, quarters=8, force=True, today=today, log=log, source=source)
    pipeline.profile = SimpleNamespace(fiscal_year_end=fiscal_year_end, cik=int(cik), name=symbol)
    pipeline.offset = offset
    pipeline.store.load(list(values), [], [])
    pipeline._l5_start({"companyId": company_id, "cik": cik})
    return pipeline


def read_report(pipeline: AcceptancePipeline, ref: FilingRef):
    """The pipeline's report step for one 10-Q/10-K, its reading stored as a run stores it. Returns the reading."""
    reading = pipeline._read_report(ref)
    if reading is not None:
        pipeline.store.record_or_fail(reading)
    return reading


def read_cells(pipeline: AcceptancePipeline, ref: FilingRef, exhibits: list, rows: list[dict]) -> None:
    """The stored-cell path: each exhibit's bytes kept as a run keeps them (`_l5_keep_exhibit`), the run's stored rows
    written (rows located by a stored locator: table, row, column), then `_l5_cell_records` builds their evidence."""
    import string

    from ..documents.document import parse_document
    combined = None
    for index, exhibit in enumerate(exhibits):
        text = pipeline.source.exhibit_html(exhibit)
        prefix = f"{string.ascii_uppercase[index]}_"
        pipeline._l5_keep_exhibit(ref, prefix, exhibit, text)
        part = parse_document(text, exhibit.url, prefix=prefix)
        combined = part if combined is None else (combined.extend(part) or combined)
    pipeline._documents[ref.accession] = combined
    pipeline.store.write(rows)
    pipeline._l5_cell_records()


def publish(pipeline: AcceptancePipeline) -> list[dict]:
    """The run's L5 step, as it runs after the v1 store."""
    return pipeline._publish_l5(pipeline._l5_derived)
