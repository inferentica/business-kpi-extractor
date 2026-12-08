"""One filing's document as the registry flow (steps/registry_flow.py) and discovery consume it — a narrow view over the
existing source interfaces (Quotiva V2 Phase 3 finalization §7.1).

`FilingDocument` gives, for one document of one filing:
- `raw`: the document's exact bytes, from the source's own `document_bytes(url)` (the pipeline's download capture);
- `registration`: its registered identity (contract v2 §2: content sha256, `document_ref`), with the actual disclosure
  time (EDGAR acceptance, second precision);
- `parsed`: the parsed document (documents/document.py), its period set;
- `facts`: the filing's XBRL facts, from the source's own `tagged_facts(ref, archive)`, and `label(member)`, the issuer's
  own label for a member (its label linkbase);
- `fiscal`: the company's fiscal naming ((end, months) -> (fiscal year, fiscal period));
- `fact_evidence(fact)`: typed XBRL evidence for a fact, confirmed in the registered bytes.
It has the attributes discovery's `process_filing` reads, so discovery runs on it unchanged.

Two sources stand behind it, both `FilingSource`-shaped (sources/base.py): the normal pipeline's own source (SEC, with
its archive and rate control: nothing new is fetched here, and no second SEC client exists), and `CachedSource`, the same
interface over the local public-source cache (`QUOTIVA_SOURCES`: `<cik>/<accession>/<file>` or
`discovery/<cik>/<accession>/<file>`), for offline tests. Nothing here imports the evaluation package."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property
from pathlib import Path
from typing import Callable

from ..documents.document import Document, parse_document
from .archive import XBRL_PARTS, submission_document, xbrl_from_parts
from .base import FilingRef
from .documents import SourceDocument

_SUFFIX = {"schema": ".xsd", "label": "_lab.xml", "presentation": "_pre.xml", "calculation": "_cal.xml",
           "definition": "_def.xml", "instance": "_htm.xml"}


def sec_url(cik: str, accession: str, document: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{document}"


def cache_root() -> Path:
    return Path(os.environ.get("QUOTIVA_SOURCES") or Path.home() / ".cache" / "kpi-extractor" / "sources").expanduser()


@dataclass
class CachedSource:
    """The source interface over the local public-source cache: the exact bytes of documents already fetched, and each
    filing's full submission for its XBRL parts. It fetches nothing."""
    root: Path | None = None
    name: str = "sec"
    language: str = "en"
    url_prefixes: tuple[str, ...] = ("https://www.sec.gov/",)

    def _path(self, cik: str, accession: str, name: str) -> Path | None:
        root = self.root or cache_root()
        for base in [root / str(int(cik)) / accession] + [root / sub / str(int(cik)) / accession
                                                          for sub in ("discovery", "identity", "mappings", "supplemental")]:
            if (base / name).exists():
                return base / name
        return None

    def _split(self, url: str) -> tuple[str, str, str]:
        parts = url.split("/Archives/edgar/data/", 1)[1].split("/")
        cik, folder, name = parts[0], parts[1], parts[-1]
        accession = f"{folder[:10]}-{folder[10:12]}-{folder[12:]}" if "-" not in folder else folder
        return cik, accession, name

    def document_bytes(self, url: str) -> bytes | None:
        cik, accession, name = self._split(url)
        path = self._path(cik, accession, name)
        return path.read_bytes() if path else None

    def tagged_facts(self, ref: FilingRef, archive=None):
        cik, accession, name = self._split(ref.source_url)
        path = self._path(cik, accession, f"{accession}.txt")
        if path is None:
            return None
        raw = path.read_bytes()
        stem = name.rsplit(".", 1)[0]
        parts = {part: data.decode("utf-8", errors="replace") for part in XBRL_PARTS
                 if (data := submission_document(raw, stem + _SUFFIX[part])) is not None}
        if "instance" not in parts:
            return None
        summary = submission_document(raw, "FilingSummary.xml")
        return xbrl_from_parts({"version": 1, "parts": parts, "period_of_report": str(ref.period_end) if ref.period_end else None,
                                "sic": None, "filing_summary": summary.decode("utf-8", errors="replace") if summary else None})


@dataclass
class FilingDocument:
    """One document of one filing, read through a source (see the module docstring). `accepted` is the EDGAR acceptance
    time, ISO with Z (or the filing day, YYYY-MM-DD, when the acceptance second is not known); `fiscal` the company's
    fiscal naming."""
    source: object
    company_id: str
    cik: str
    accession: str
    document: str
    form: str
    document_type: str
    period_end: date | None
    accepted: str
    fiscal: Callable | None = None
    archive: object = None
    _facts_override: list | None = field(default=None, repr=False)
    # The pipeline's own FilingRef for the filing (with the source's filing object), when the document comes from a run:
    # the source's tagged_facts reads the filing through it (the SEC source needs its filing object).
    source_ref: FilingRef | None = field(default=None, repr=False)

    @property
    def url(self) -> str:
        return sec_url(self.cik, self.accession, self.document)

    @property
    def disclosed_at(self) -> str:
        return self.accepted

    @property
    def ref(self) -> FilingRef:
        if self.source_ref is not None:
            return self.source_ref
        return FilingRef(self.accession, self.form, self.period_end, "periodic_report", self.url, self.period_end)

    @cached_property
    def raw(self) -> bytes:
        raw = self.source.document_bytes(self.url)
        if not isinstance(raw, bytes):
            raise FileNotFoundError(f"{self.accession}/{self.document}: the source holds no bytes for it")
        return raw

    @cached_property
    def registration(self) -> SourceDocument:
        return SourceDocument.from_bytes(self.raw, company_id=self.company_id, cik=self.cik, document=self.document,
                                         document_type=self.document_type, url=self.url, capture="download",
                                         accession=self.accession, form=self.form, disclosed_at=self.accepted,
                                         # EDGAR's acceptance second when the source knows it, else the filing day.
                                         disclosed_precision="second" if "T" in self.accepted else "date",
                                         disclosed_basis="edgar_acceptance" if "T" in self.accepted else "filing_date")

    @cached_property
    def parsed(self) -> Document:
        document = parse_document(self.raw, self.url)
        document.set_period(self.period_end)
        return document

    @cached_property
    def _xbrl(self):
        if self.document_type not in ("10-Q", "10-K", "20-F", "40-F", "6-K"):
            return None
        return self.source.tagged_facts(self.ref, self.archive)

    @cached_property
    def facts(self) -> list:
        from ..owner.resolve import facts_of
        if self._facts_override is not None:
            return self._facts_override
        return facts_of(self._xbrl.facts.to_dataframe()) if self._xbrl is not None else []

    @cached_property
    def inline_facts(self) -> list:
        """The document's own Inline XBRL facts (each keeping its source fact, so evidence reopens it in these bytes): what
        the registry's mappings read (mappings/reuse.py)."""
        from ..mappings.candidates import facts_from_xbrl
        from ..xbrl.evidence import facts_in
        try:
            return facts_from_xbrl(list(facts_in(self.raw)))
        except Exception:  # noqa: BLE001 - a document that is no Inline XBRL has no facts
            return []

    @cached_property
    def inline_cells(self) -> dict:
        """Where each inline XBRL fact's elements sit in the document's tables (discovery/equivalence.py)."""
        from ..discovery.equivalence import inline_cells
        return inline_cells(self.raw, self.registration.document_ref)

    def label(self, member: str) -> str | None:
        from ..xbrl.labels import official_labels
        catalog = getattr(self._xbrl, "element_catalog", None) or {}
        key = next((name for name in catalog if name.endswith("_" + member) and name.split("_", 1)[1] == member), None)
        return official_labels(catalog)(key.replace("_", ":", 1)) if key else None

    def fact_evidence(self, fact):
        from ..xbrl.evidence import confirm_in_document, fact_from_frame_row, xbrl_evidence
        if fact.row is None:
            return (), ()
        candidate = fact_from_frame_row(fact.row)
        confirmed = confirm_in_document(candidate, self.raw) if candidate else None
        if confirmed is None:
            return (), ()
        return (xbrl_evidence(confirmed, self.registration, self.raw),), (self.registration.payload(),)


@dataclass
class PipelineSource:
    """The normal pipeline's own source behind the same view: a document's exact bytes from the filing's archived full
    submission (sources/archive.py `submission_bytes`), else the bytes the source itself kept (`document_bytes`, when it
    has them); XBRL through the source's `tagged_facts` with the run's archive. It reads through what the pipeline already
    uses (archive and source, with their own rate control) and fetches nothing new."""
    source: object
    archive: object = None

    def document_bytes(self, url: str) -> bytes | None:
        accession_folder, name = url.rstrip("/").split("/")[-2:]
        accession = f"{accession_folder[:10]}-{accession_folder[10:12]}-{accession_folder[12:]}"
        submission = self.archive.submission_bytes(accession) if self.archive is not None else None
        if submission is not None and (data := submission_document(submission, name)) is not None:
            return data
        fetched = getattr(self.source, "document_bytes", None)
        return fetched(url) if callable(fetched) else None

    def tagged_facts(self, ref: FilingRef, archive=None):
        return self.source.tagged_facts(ref, archive or self.archive)
