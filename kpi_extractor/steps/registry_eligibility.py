"""The ISOLATED LOCAL TEST eligibility of candidate mappings (Quotiva V2 Phase 3 finalization §8.1 step 3, §11.1 step 8).

Not part of the registry flow and never of production: a separate, explicit step a local acceptance takes between two
disclosures, so the later one can be read through a mapping the earlier one proposed. It needs QUOTIVA_LOCAL_TEST=on
(mappings/authority.py) and the backend accepts its `test_active` only in a database with quotiva.local_test = on; it is
NOT production promotion (Phase 4 owns promotion). For each candidate mapping the registry lists for the company:
1. the held-out replay (mappings/replay.py): the target filings are not the ones the candidate came from and were filed
   after them, within the cutoff; the planner reads with the mapping and the target's bytes alone;
2. the expectations — written independently from the disclosure before the replay (a file the test keeps) — are bound to
   the registry's series by the registry's own names and only then compared;
3. a passing replay is recorded `replay_validated` (its summary), then `test_active` (the isolated authority), through the
   control plane's `publish`. A failing one stays a candidate, with the failures reported."""
from __future__ import annotations

import json
from datetime import date

from ..discovery.model import normalized
from ..mappings import authority
from ..mappings.record import MappingRecord
from ..mappings.replay import Expectation, Filing, PriorState, ReplayCase, ReplayRefused, replay
from ..ops.publication import operation_id
from ..registry.view import RegistryView


def eligibility(control, company_id: str, targets: list, derived_from: list[Filing], expectations: list[dict],
                cutoff: date, *, actor_ref: str = "pipeline-v2:test-eligibility",
                evidence_loader=None, expectation_provenance: dict[str, list] | list | None = None,
                cutoff_timestamp: str | None = None, cutoff_precision: str | None = None,
                allow_legacy_diagnostic: bool = False) -> dict:
    """`targets`: FilingDocuments (sources/filing_bytes.py) held out for the replay; `expectations`: [{target, group,
    label, fiscal_year, fiscal_period, period_end, value, unit, currency}] written from the disclosure beforehand.

    CRI-03 strict default: requires `evidence_loader` and `expectation_provenance` and validates via
    `validate_risk_tiered_replay` -> `authority.replay_validated(..., strict=True)` + `authority.test_active(...,
    verdict=verdict, strict=True)` sending `contract_version: 3`. Set `allow_legacy_diagnostic=True` ONLY for
    explicit pre-S4 diagnostic tests."""
    from ..mappings.lifecycle import ReplayExpectationProvenance, validate_risk_tiered_replay

    view = RegistryView.from_answer(control.call("l5_registry")).get(company_id) or RegistryView(company_id)
    by_accession = {t.accession: t for t in targets}
    filings = [Filing(t.accession, t.form, date.fromisoformat(t.accepted[:10])) for t in targets] + list(derived_from)
    states, report = [], {"validated": [], "failed": [], "refused": []}
    strict_mode = not allow_legacy_diagnostic
    contract_version = 3 if strict_mode else 2
    for item in view.mappings:
        if item.get("state") != "candidate":
            continue
        metric = view.metric(item.get("metric_id")) or {}
        record = MappingRecord.from_view(item, metric.get("metric_key") or "", company_id)
        if strict_mode and (evidence_loader is None or expectation_provenance is None):
            report["refused"].append({
                "mapping_id": record.mapping_id,
                "series": record.line,
                "why": "strict eligibility requires evidence_loader and expectation_provenance (fail-closed)",
            })
            continue
        # The series' names: the registry's aliases, and its entity's description (what discovery established it as).
        entity = view.entity(metric.get("entity_id")) or {}
        names = {normalized(name) for name in [*view.aliases(item.get("metric_id") or ""), entity.get("description") or ""] if name}
        months = 12 if record.period_semantics == "year" else 3
        cases = [ReplayCase(Filing(t.accession, t.form, date.fromisoformat(t.accepted[:10])), *t.fiscal(t.period_end, months),
                            t.period_end) for t in targets if t.form in record.filing_types and t.period_end]
        held: frozenset = frozenset()   # the replay reads periods the series did not hold at the cutoff

        def expected(record=record, names=names) -> list[Expectation]:
            out = []
            for e in expectations:
                if e["group"] != record.group_key or normalized(e["label"]) not in names:
                    continue
                out.append(Expectation(e["target"], record.metric_key, record.group_key, record.kpi_key, record.definition_ref,
                                       record.basis_ref, e["fiscal_year"], e["fiscal_period"], e["period_end"],
                                       e.get("unit", "currency"), e.get("currency", "USD"), float(e["value"]),
                                       {"kind": record.source_kind}))
            return out

        def opener(filing: Filing):
            document = by_accession[filing.accession]
            return document.inline_facts, document.parsed

        try:
            result = replay(record, cases, opener, PriorState(cutoff, tuple(filings), held), derived_from=tuple(derived_from),
                            expectations=expected)
        except ReplayRefused as error:
            report["refused"].append({"mapping_id": record.mapping_id, "series": record.line, "why": str(error)})
            continue
        if not result.passed:
            report["failed"].append({"mapping_id": record.mapping_id, "series": record.line, "summary": result.summary})
            continue
        if strict_mode:
            raw_prov = (
                expectation_provenance.get(record.mapping_id, expectation_provenance.get(record.line, []))
                if isinstance(expectation_provenance, dict)
                else list(expectation_provenance)
            )
            prov_list = [
                p if isinstance(p, ReplayExpectationProvenance) else ReplayExpectationProvenance(**p)
                for p in raw_prov
            ]
            verdict = validate_risk_tiered_replay(
                record,
                result,
                expectation_provenance=prov_list,
                evidence_loader=evidence_loader,
                cutoff_timestamp=cutoff_timestamp,
                cutoff_precision=cutoff_precision,
                view=view,
            )
            if not verdict.passed:
                report["failed"].append({
                    "mapping_id": record.mapping_id,
                    "series": record.line,
                    "summary": verdict.summary,
                    "problems": list(verdict.problems),
                })
                continue
            states += [
                authority.replay_validated(record, verdict, strict=True),
                authority.test_active(record, verdict=verdict, strict=True),
            ]
            report["validated"].append({"mapping_id": record.mapping_id, "series": record.line, "summary": verdict.summary})
        else:
            states += [
                authority.replay_validated(record, result, strict=False),
                authority.test_active(record, strict=False),
            ]
            report["validated"].append({"mapping_id": record.mapping_id, "series": record.line, "summary": result.summary})
    # Two batches: the registry test-activates only a mapping already recorded replay-validated.
    report["answers"] = []
    for state in ("replay_validated", "test_active"):
        batch = [item for item in states if item["state"] == state]
        if not batch:
            continue
        request = {"contract_version": contract_version, "actor": {"kind": "extractor", "ref": actor_ref},
                   "mapping_states": batch}
        request["operation_id"] = operation_id(control.run_id or "", f"test-eligibility:{state}", company_id,
                                               json.dumps(batch, sort_keys=True, default=str))
        report["answers"].append(control.call("publish", contract_version=contract_version, request=request))
    return report


def run_cli(argv: list[str] | None = None) -> int:
    import argparse

    from ..domain.fiscal import fiscal_label
    from ..ops.control import LocalControlPlane
    from ..sources.filing_bytes import CachedSource, FilingDocument

    parser = argparse.ArgumentParser(prog="registry_eligibility")
    parser.add_argument("--control-url", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--company", required=True)
    parser.add_argument("--cik", required=True)
    parser.add_argument("--fye", required=True)
    parser.add_argument("--target", action="append", required=True, help="accession|document|form|type|accepted|period_end")
    parser.add_argument("--derived-from", action="append", required=True, help="accession|form|filed")
    parser.add_argument("--expectations", required=True, help="a JSON file of independent expectations")
    parser.add_argument("--cutoff", required=True)
    args = parser.parse_args(argv)
    control = LocalControlPlane(args.control_url, args.run_id)
    fiscal = lambda end, months: fiscal_label(end, args.fye, annual=months == 12)  # noqa: E731
    source = CachedSource()
    targets = []
    for spec in args.target:
        accession, name, form, kind, accepted, end = spec.split("|")
        targets.append(FilingDocument(source, args.company, args.cik, accession, name, form, kind,
                                      date.fromisoformat(end) if end else None, accepted, fiscal))
    derived = [Filing(a, f, date.fromisoformat(d)) for a, f, d in (s.split("|") for s in args.derived_from)]
    with open(args.expectations) as handle:
        expectations = json.load(handle)
    print(json.dumps(eligibility(control, args.company, targets, derived, expectations, date.fromisoformat(args.cutoff)),
                     default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli())
