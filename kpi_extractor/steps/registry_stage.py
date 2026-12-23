"""The pipeline's gated registry step (Quotiva V2 Phase 3 finalization §7.3; Phase 4 P4-07): a mixin of SymbolPipeline
whose only work, when both QUOTIVA_REGISTRY_DEV_PATH=1 and L5_PUBLISH_ENABLED are set (local development; never
production), is to hand the run's periodic reports and earnings releases to the registry flow (steps/registry_flow.py).
Off, it imports and calls nothing: the flow, the discovery readers and the mapping lane are loaded only once the gate
is open."""
from __future__ import annotations

import os


_ANY_CORE_GATE = (
    "QUOTIVA_DETERMINISTIC_IDENTITY_PUBLISH",
    "KPI_IDENTITY_ASSIST",
    "QUOTIVA_OWNER_REGISTRY_REFRESH",
    "QUOTIVA_MAPPING_LIFECYCLE_PERSIST",
    "QUOTIVA_AUTO_PROMOTE_MAPPINGS",
)


def stage_enabled(env=None) -> bool:
    """registry_flow.registry_flow_enabled, read without importing the flow: the development path AND publication."""
    environment = os.environ if env is None else env
    return environment.get("QUOTIVA_REGISTRY_DEV_PATH") == "1" and environment.get("L5_PUBLISH_ENABLED") in ("true", "1")


def _validate_gates_if_any_set(env=None, *, no_ai: bool = False) -> None:
    """B3-C2 §5.2: reject invalid Core feature-gate combinations before side effects while preserving zero-import V1."""
    environment = os.environ if env is None else env
    if any(str(environment.get(flag, "") or "").strip() in ("1", "true") for flag in _ANY_CORE_GATE):
        from .feature_gates import read_feature_gates
        read_feature_gates(environment, no_ai=no_ai)


def _recorded_period(filing: dict | None):
    from datetime import date
    value = (filing or {}).get("period_end")
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def _reported_period(ref):
    from datetime import date
    value = getattr(getattr(ref, "filing", None), "period_of_report", None)
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def accepted_at(ref) -> str:
    """EDGAR's acceptance second for the filing (its listing's acceptanceDateTime, as the source's filing object holds
    it), ISO with Z; the filing day when the source does not know it."""
    accepted = getattr(getattr(ref, "filing", None), "acceptance_datetime", None)
    text = accepted.isoformat() if hasattr(accepted, "isoformat") else str(accepted or "")
    if "T" in text:
        return text.replace("+00:00", "Z").split(".")[0].rstrip("Z") + "Z"
    return str(ref.filed)[:10]


def _load_registry_flow():
    from .registry_flow import RegistryFlow, build_owner_registry_resolution
    return RegistryFlow, build_owner_registry_resolution


class RegistryStage:
    """The pipeline's step (a mixin of SymbolPipeline): after the run's V1 work and its L5 step, each periodic report
    and earnings release this run read goes through the registry flow — only when `registry_flow_enabled()` (never in
    production: it is off unless QUOTIVA_REGISTRY_DEV_PATH=1 and L5_PUBLISH_ENABLED are both set). Owner-built and
    automated companies alike: the flow reads the same registry contracts for both, and an automated reading needs no
    owner mapping. Off, it does nothing at all (no import of the flow's readers, no call)."""

    def _owner_registry_resolution(self, spec: dict, values: list[dict], reports: list = (), releases: list = ()):
        _validate_gates_if_any_set(no_ai=True)
        if os.environ.get("QUOTIVA_OWNER_REGISTRY_REFRESH") != "1" or not stage_enabled():
            return None, None
        from ..ops.control import ControlError
        book = getattr(self, "_l5_book", None)
        company_id = getattr(book, "company_id", None)
        if company_id is None:
            company_id = self._run_company(ControlError)
        if company_id is None:
            return None, None
        _, build_owner_registry_resolution = _load_registry_flow()
        fye = getattr(getattr(self, "profile", None), "fiscal_year_end", None)
        return build_owner_registry_resolution(
            self.control, company_id, spec, values, reports=reports, releases=releases, fiscal_year_end=fye,
        )

    def _registry_stage(self, reports: list, releases: list = (), *, no_ai: bool = False) -> list[dict]:
        _validate_gates_if_any_set(no_ai=no_ai)
        if not stage_enabled():
            return []
        from ..domain.fiscal import fiscal_label
        from ..ops.control import ControlError
        from .feature_gates import read_feature_gates
        from ..sources.filing_bytes import FilingDocument, PipelineSource
        RegistryFlow, _ = _load_registry_flow()
        read_feature_gates(no_ai=no_ai)
        book = getattr(self, "_l5_book", None)
        company_id = getattr(book, "company_id", None)
        if company_id is None:
            company_id = self._run_company(ControlError)
        if company_id is None:
            self.log(f"{self.symbol}: registry flow: the company's ID is not known, nothing read")
            return []
        fye = self.profile.fiscal_year_end
        fiscal = lambda end, months: fiscal_label(end, fye, annual=months == 12)  # noqa: E731
        source = PipelineSource(self.source, self.archive)
        proposer = None if no_ai else getattr(self, "_identity_proposer", None)
        verifier = None if no_ai else getattr(self, "_identity_verifier", None)
        flow = RegistryFlow(self.control, company_id, log=self.log, job=f"registry:{self.symbol}", fiscal_year_end=fye,
                            proposer=proposer, verifier=verifier, no_ai=no_ai)
        out, history = [], []
        all_docs = sorted([*(reports or ()), *(releases or ())], key=lambda r: (r.filed, r.accession))
        for ref in all_docs:
            # The automated path's report refs carry no period (the XBRL reading records it on the filing); the owner
            # path's and release refs carry the filing's own period of report.
            period_end = ref.period_end or _recorded_period(self.filings.get(ref.accession)) or _reported_period(ref)
            if period_end is None or not ref.source_url:
                self.log(f"{self.symbol}: registry flow {ref.accession}: no period or document, not read")
                continue
            name = ref.source_url.rsplit("/", 1)[-1]
            doc_kind = "earnings_release" if getattr(ref, "role", "") == "earnings_release" else ref.form
            document = FilingDocument(source, company_id, str(self.profile.cik), ref.accession, name, ref.form, doc_kind,
                                      period_end, accepted_at(ref), fiscal, self.archive, source_ref=ref)
            try:
                out.append(flow.process(document, history=history[-1:]).record())
            except (ControlError, FileNotFoundError) as error:
                self.log(f"{self.symbol}: registry flow {ref.accession}: {error}"[:300])
            history.append(document)
        return out

    def _run_company(self, control_error) -> str | None:
        """The company's ID when the run's slot book could not name it (a company with nothing published yet: no slot
        to infer it from): `l5_slots` lists the run's locked companies with their CIKs; the one with this filer's CIK."""
        try:
            answer = self.control.call("l5_slots")
        except control_error as error:
            self.log(f"{self.symbol}: registry flow: the run's companies not read: {error}"[:300])
            return None
        answer = (answer or {}).get("result", answer or {})
        matches = [c.get("company_id") for c in answer.get("companies") or []
                   if str(c.get("cik") or "").lstrip("0") == str(self.profile.cik)]
        return matches[0] if len(matches) == 1 else None
