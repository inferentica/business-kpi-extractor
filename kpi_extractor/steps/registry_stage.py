"""The pipeline's gated registry step (Quotiva V2 Phase 3 finalization §7.3): a mixin of SymbolPipeline whose only work,
when both QUOTIVA_REGISTRY_DEV_PATH=1 and L5_PUBLISH_ENABLED are set (local development; never production), is to hand the
run's periodic reports to the registry flow (steps/registry_flow.py). Off, it imports and calls nothing: the flow, the
discovery readers and the mapping lane are loaded only once the gate is open."""
from __future__ import annotations

import os


def stage_enabled(env=None) -> bool:
    """registry_flow.registry_flow_enabled, read without importing the flow: the development path AND publication."""
    environment = os.environ if env is None else env
    return environment.get("QUOTIVA_REGISTRY_DEV_PATH") == "1" and environment.get("L5_PUBLISH_ENABLED") in ("true", "1")


class RegistryStage:
    """The pipeline's step (a mixin of SymbolPipeline): after the run's V1 work and its L5 step, each periodic report this
    run read goes through the registry flow — only when `registry_flow_enabled()` (never in production: it is off unless
    QUOTIVA_REGISTRY_DEV_PATH=1 and L5_PUBLISH_ENABLED are both set). Owner-built and automated companies alike: the
    flow reads the same registry contracts for both, and an automated reading needs no owner mapping. Off, it does
    nothing at all (no import of the flow's readers, no call)."""

    def _registry_stage(self, reports: list) -> list[dict]:
        if not stage_enabled():
            return []
        from ..domain.fiscal import fiscal_label
        from ..ops.control import ControlError
        from .registry_flow import RegistryFlow
        from ..sources.filing_bytes import FilingDocument, PipelineSource
        book = getattr(self, "_l5_book", None)
        company_id = getattr(book, "company_id", None)
        if company_id is None:
            self.log(f"{self.symbol}: registry flow: the company's ID is not known, nothing read")
            return []
        fye = self.profile.fiscal_year_end
        fiscal = lambda end, months: fiscal_label(end, fye, annual=months == 12)  # noqa: E731
        source = PipelineSource(self.source, self.archive)
        flow = RegistryFlow(self.control, company_id, log=self.log, job=f"registry:{self.symbol}", fiscal_year_end=fye)
        out, history = [], []
        for ref in sorted(reports, key=lambda r: r.filed):
            if ref.period_end is None or not ref.source_url:
                continue
            name = ref.source_url.rsplit("/", 1)[-1]
            document = FilingDocument(source, company_id, str(self.profile.cik), ref.accession, name, ref.form, ref.form,
                                      ref.period_end, str(ref.filed)[:10], fiscal, self.archive)
            try:
                out.append(flow.process(document, history=history[-1:]).record())
            except (ControlError, FileNotFoundError) as error:
                self.log(f"{self.symbol}: registry flow {ref.accession}: {error}"[:300])
            history.append(document)
        return out
