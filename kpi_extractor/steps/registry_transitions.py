"""General transition-candidate builder, unit propagation, and refresh disposition helpers (FDT-S4, CRI-01 & CRI-02).

Replaces the MERGED-only relationship extraction in `RegistryFlow` with a single helper covering all 9 canonical
transition types (`SAME`, `RENAMED`, `SPLIT`, `MERGED`, `REDEFINED`, `BASIS_CHANGE`, `RECLASSIFIED`, `NEW`,
`DISCONTINUED`) plus held individual discoveries, while preserving actual discovery metadata (`measure`, `subject_kind`,
`unit`, `currency`, `unit_descriptor`, `period_semantics`) with ZERO silent `"revenue"` / `"entity"` / `"currency"`
defaults.
"""
from __future__ import annotations

import re

from ..discovery.establish import merged_relationship
from ..discovery.model import Known, normalized
from ..discovery.sentences import definition_statements, quotes_of
from ..mappings.lifecycle import classify_mapping_failure
from ..registry.requests import Quote, relationship
from ..registry.view import RegistryView

_SPLIT_RE = re.compile(r"\b(?:split|separated|divided|disaggregated|broken out)\s+into\b", re.I)
_RENAME_RE = re.compile(r"\b(?:renamed|formerly known as|changed the name of)\b", re.I)
_REDEFINE_RE = re.compile(r"\b(?:redefined|no longer includes?|now includes?|revised (?:its )?definition)\b", re.I)
_RECLASS_RE = re.compile(r"\b(?:reclassified|realigned|reorganized|moved from|transferred from)\b", re.I)
_BASIS_RE = re.compile(r"\b(?:recast|retrospectively|comparative basis|accounting basis|reporting basis)\b", re.I)
_CONTINUITY_RE = re.compile(r"\b(?:remains? unchanged|unchanged from prior)\b", re.I)

_TRANSIENT_HINTS = ("timeout", "rate_limit", "rate limit", "5xx", "503", "502", "504", "unavailable", "network")
_HOLD_HINTS = ("missing_exhibit", "parser_error", "unreadable", "incomplete_filing", "no xbrl", "no document")
_NOT_APPLICABLE_HINTS = (
    "mapping not applicable",
    "does not read",
    "outside the mapping's effective periods",
    "not active",
)
_PERIOD_SEMANTICS_BY_CLASS = {
    "quarter": "quarter",
    "half": "half",
    "nine_months": "nine_months",
    "year": "year",
    "instant_point": "instant",
    "instant": "instant",
    "ytd": "ytd",
    "transition_stub": "transition_stub",
    "stub": "transition_stub",
    "custom_duration": "custom_duration",
}
_PERIOD_SEMANTICS_BY_CODE = {
    "Q1": "quarter",
    "Q2": "quarter",
    "Q3": "quarter",
    "Q4": "quarter",
    "H1": "half",
    "H2": "half",
    "9M": "nine_months",
    "FY": "year",
}
PERSISTENT_LIFECYCLE_STATES = frozenset({"quarantine", "incompatible", "retired"})


def period_semantics_for_reading(reading) -> str:
    """Resolve `source_mappings.period_semantics` from actual reading metadata without coercing stubs to quarter."""
    cls = str(getattr(reading, "period_classification", None) or "").strip().lower()
    if cls in _PERIOD_SEMANTICS_BY_CLASS:
        return _PERIOD_SEMANTICS_BY_CLASS[cls]
    fp = str(getattr(reading, "fiscal_period", "") or "").upper()
    if fp in _PERIOD_SEMANTICS_BY_CODE:
        return _PERIOD_SEMANTICS_BY_CODE[fp]
    if fp.endswith("M") and fp[:-1].isdigit():
        return "custom_duration"
    return "transition_stub" if fp else "quarter"


def candidate_unit_fields(discovery, reading, fallback_currency: str = "USD") -> dict:
    """Propagate actual `unit`, `currency`, `unit_descriptor`, and `period_semantics` from a discovery reading.

    Never hardcodes `"unit": "currency"` for counts, percentages, ratios, bps, or physical units.
    """
    desc = getattr(reading, "unit_descriptor", None) or getattr(discovery, "unit_descriptor", None)
    raw_unit = getattr(reading, "unit", None) or getattr(discovery, "unit", None)
    if isinstance(desc, dict):
        unit = raw_unit or ("currency" if desc.get("currency") else (desc.get("unit_code") or "amount"))
        currency = getattr(reading, "currency", None) or desc.get("currency")
    else:
        unit = raw_unit or "amount"
        currency = getattr(reading, "currency", None)
    if unit == "currency" and not currency:
        currency = fallback_currency
    return {
        "unit": unit,
        "currency": currency,
        "unit_descriptor": dict(desc) if isinstance(desc, dict) else None,
        "period_semantics": period_semantics_for_reading(reading),
    }


def _series_context(view: RegistryView, company_id: str, series_list: list[tuple[str, str]], *,
                    basis_of=None, structure: str = "original", period: dict | None = None) -> dict | None:
    if not series_list:
        return None
    group, kpi = series_list[0]
    links = view.links_of(group, kpi, period) if period else view.links_of(group, kpi)
    if links:
        link = links[0]
        return {
            "group_key": group,
            "kpi_key": kpi,
            "metric_id": link.get("metric_id"),
            "definition_ref": link.get("definition_ref"),
            "basis_ref": link.get("basis_ref"),
        }
    out = {"group_key": group, "kpi_key": kpi}
    if basis_of is not None:
        out["basis_ref"] = basis_of(group, structure)
    return out


def _subject_refs_for(view: RegistryView, from_series: list[tuple[str, str]], to_series: list[tuple[str, str]],
                      period: dict | None = None) -> dict[str, dict]:
    refs: dict[str, dict] = {}
    for side, pairs in (("from", from_series), ("to", to_series)):
        if not pairs:
            continue
        group, kpi = pairs[0]
        links = view.links_of(group, kpi, period) if period else view.links_of(group, kpi)
        if links:
            mid = links[0].get("metric_id")
            metric = view.metric(mid) if mid else None
            refs[side] = {
                "group_key": group,
                "kpi_key": kpi,
                **({"metric_id": mid} if mid else {}),
                **({"entity_id": metric.get("entity_id")} if metric and metric.get("entity_id") else {}),
            }
        else:
            refs[side] = {"group_key": group, "kpi_key": kpi}
    return refs


def _make_candidate_rel(
    company_id: str,
    view: RegistryView,
    rel_type: str,
    from_series: list[tuple[str, str]],
    to_series: list[tuple[str, str]],
    cited_quotes: list[Quote],
    effective: dict | None,
    *,
    rationale: str,
    measure: str | None = None,
    subject_kind: str | None = None,
    old_label: str | None = None,
    new_label: str | None = None,
    basis_of=None,
    structure: str = "original",
    analytical_placement: dict | None = None,
) -> dict:
    from_ctx = _series_context(view, company_id, from_series, basis_of=basis_of, structure=structure, period=effective)
    to_ctx = _series_context(view, company_id, to_series, basis_of=basis_of, structure=structure, period=effective)
    context: dict = {}
    if from_ctx:
        context["from"] = from_ctx
    if to_ctx:
        context["to"] = to_ctx
    rel = relationship(
        company_id,
        rel_type,
        from_series,
        to_series,
        [q.token for q in cited_quotes],
        effective_from=effective,
        decided_by=f"candidate:transition-{rel_type.lower()}",
        decision={
            "method": "deterministic_candidate",
            "rationale": rationale,
            "measure": measure,
            "subject_kind": subject_kind,
            "old_label": old_label,
            "new_label": new_label,
            "from_context": from_ctx,
            "to_context": to_ctx,
            "subject_refs": _subject_refs_for(view, from_series, to_series, effective),
            **({"analytical_placement": analytical_placement} if analytical_placement else {}),
        },
        context=context or None,
    )
    return rel


def _def_quotes(document, history, company_id: str, old_names: set[str], new_names: set[str]) -> tuple[list[Quote], list[dict]]:
    extra_q: list[Quote] = []
    extra_docs: list[dict] = []
    if old_names:
        for earlier in history:
            found = [s for s in definition_statements(earlier.parsed) if normalized(s.new_name or "") in old_names]
            if found:
                extra_docs.append(earlier.registration.payload())
                extra_q += [
                    Quote(**{**q.__dict__, "purpose": "old_definition"})
                    for q in quotes_of(found, earlier.parsed, company_id, earlier.registration.document_ref, earlier.raw)
                    if q.reopened
                ]
    if new_names:
        found_new = [s for s in definition_statements(document.parsed) if normalized(s.new_name or "") in new_names]
        if found_new:
            extra_q += [
                Quote(**{**q.__dict__, "purpose": "new_definition"})
                for q in quotes_of(found_new, document.parsed, company_id, document.registration.document_ref, document.raw)
                if q.reopened
            ]
    return extra_q, extra_docs


def _stmt_names(statement, known_lines: list, plans: list) -> tuple[list, list]:
    text = normalized(statement.quote)
    old_hits = [
        line for line in known_lines
        if any(normalized(lbl) and normalized(lbl) in text for lbl in line.labels)
    ]
    new_hits = [
        plan for plan in plans
        if plan.state == "established" and plan.series
        and (normalized(plan.discovery.label) in text or (statement.new_name and normalized(plan.discovery.label) == normalized(statement.new_name)))
    ]
    return old_hits, new_hits


def build_transition_candidates(
    company_id: str,
    view: RegistryView,
    establisher,
    discoveries: list,
    known: Known,
    statements: list,
    quotes: list[Quote],
    document,
    history: list,
    effective: dict | None,
    *,
    basis_of=None,
) -> tuple[list[dict], list[Quote], list[dict], list[dict]]:
    """Build candidate transitions across ALL 9 canonical types plus held individual discoveries.

    Returns `(candidate_relationships, extra_quotes, extra_documents, held_discoveries)`.
    NEVER silently defaults missing `measure` or `subject_kind` to `"revenue"` or `"entity"`.
    """
    plans = establisher.plan(discoveries)
    ended_by_group = {
        d.group_key: list((d.detail or {}).get("ended") or [])
        for d in discoveries
        if d.kind == "reporting_change" and (d.signature or {}).get("change") == "structure"
    }
    all_known = [line for lines in known.groups().values() for line in lines]
    reopened_quotes = [q for q in quotes if q.reopened]
    out: list[dict] = []
    extra_quotes: list[Quote] = []
    extra_docs: list[dict] = []
    matched_gone: set[tuple[str, str]] = set()
    matched_new: set[tuple[str, str]] = set()

    for statement in statements:
        text = statement.quote or ""
        purpose = getattr(statement, "purpose", "")
        old_hits, new_hits = _stmt_names(statement, all_known, plans)
        cited = [q for q in reopened_quotes if q.quote == text or q.purpose in ("relationship", "basis", "continuity")]
        # 1. MERGED: combination statement matching established successor and >= 2 ended predecessors
        if purpose == "relationship" and statement.new_name:
            succ_norm = normalized(statement.new_name)
            for plan in plans:
                if plan.state != "established" or not plan.series or normalized(plan.discovery.label) != succ_norm:
                    continue
                group = plan.series[0]
                ended_set = set(ended_by_group.get(group) or [])
                named_gone = [
                    line for line in old_hits
                    if line.group_key == group and (
                        line.kpi_key in ended_set or any(normalized(label) in ended_set for label in line.labels)
                    )
                ]
                gone = named_gone if len(named_gone) >= 2 else [
                    line for line in known.groups().get(group, [])
                    if line.kpi_key in ended_set or any(normalized(label) in ended_set for label in line.labels)
                ]
                if len(gone) < 2:
                    continue
                old_names = {normalized(lbl) for line in gone for lbl in line.labels}
                dq, dd = _def_quotes(document, history, company_id, old_names, {succ_norm})
                extra_quotes += [q for q in dq if q not in extra_quotes]
                extra_docs += dd
                from_pairs = sorted({(l.group_key, l.kpi_key) for l in gone})
                rel = merged_relationship(company_id, from_pairs, plan.series, cited + dq, effective)
                from_ctx = _series_context(view, company_id, from_pairs, basis_of=basis_of, period=effective)
                to_ctx = _series_context(view, company_id, [plan.series], basis_of=basis_of, period=effective)
                rel["context"] = {k: v for k, v in (("from", from_ctx), ("to", to_ctx)) if v}
                rel["decision"] = {
                    **(rel.get("decision") or {}),
                    "measure": plan.discovery.measure,
                    "subject_kind": plan.discovery.entity_kind,
                    "from_context": from_ctx,
                    "to_context": to_ctx,
                    "subject_refs": _subject_refs_for(view, from_pairs, [plan.series], effective),
                }
                out.append(rel)
                matched_gone.update(from_pairs)
                matched_new.add(plan.series)
                continue

        # 2. SPLIT: 1 predecessor -> >= 2 successors
        if _SPLIT_RE.search(text) and len(old_hits) == 1 and len(new_hits) >= 2:
            from_pairs = [(old_hits[0].group_key, old_hits[0].kpi_key)]
            to_pairs = sorted({p.series for p in new_hits if p.series})
            out.append(_make_candidate_rel(
                company_id, view, "SPLIT", from_pairs, to_pairs, cited, effective,
                rationale="issuer statement describes a split into multiple successor series",
                measure=new_hits[0].discovery.measure, subject_kind=new_hits[0].discovery.entity_kind,
                old_label=next(iter(old_hits[0].labels), None), new_label=new_hits[0].discovery.label,
                basis_of=basis_of,
            ))
            matched_gone.update(from_pairs)
            matched_new.update(to_pairs)
        # 3. RENAMED: 1 predecessor -> 1 successor
        elif _RENAME_RE.search(text) and len(old_hits) == 1 and len(new_hits) == 1:
            from_pairs = [(old_hits[0].group_key, old_hits[0].kpi_key)]
            to_pairs = [new_hits[0].series]
            out.append(_make_candidate_rel(
                company_id, view, "RENAMED", from_pairs, to_pairs, cited, effective,
                rationale="issuer statement describes a rename of an existing series",
                measure=new_hits[0].discovery.measure, subject_kind=new_hits[0].discovery.entity_kind,
                old_label=next(iter(old_hits[0].labels), None), new_label=new_hits[0].discovery.label,
                basis_of=basis_of,
            ))
            matched_gone.update(from_pairs)
            matched_new.update(to_pairs)
        # 4. RECLASSIFIED: predecessor moved/realigned to successor
        elif _RECLASS_RE.search(text) and old_hits and new_hits:
            from_pairs = sorted({(l.group_key, l.kpi_key) for l in old_hits})
            to_pairs = sorted({p.series for p in new_hits if p.series})
            out.append(_make_candidate_rel(
                company_id, view, "RECLASSIFIED", from_pairs, to_pairs, cited, effective,
                rationale="issuer statement describes a reclassification across reporting lines",
                measure=new_hits[0].discovery.measure, subject_kind=new_hits[0].discovery.entity_kind,
                old_label=next(iter(old_hits[0].labels), None), new_label=new_hits[0].discovery.label,
                basis_of=basis_of,
            ))
            matched_gone.update(from_pairs)
            matched_new.update(to_pairs)
        # 5. REDEFINED: definition change statement for existing line(s)
        elif _REDEFINE_RE.search(text) and old_hits:
            from_pairs = sorted({(l.group_key, l.kpi_key) for l in old_hits})
            to_pairs = sorted({p.series for p in new_hits if p.series}) or from_pairs
            out.append(_make_candidate_rel(
                company_id, view, "REDEFINED", from_pairs, to_pairs, cited, effective,
                rationale="issuer statement describes a definition change",
                measure=new_hits[0].discovery.measure if new_hits else None,
                subject_kind=new_hits[0].discovery.entity_kind if new_hits else None,
                old_label=next(iter(old_hits[0].labels), None),
                new_label=new_hits[0].discovery.label if new_hits else None,
                basis_of=basis_of,
            ))
        # 6. BASIS_CHANGE: recast / retrospective basis statement
        elif (purpose == "basis" or _BASIS_RE.search(text)) and old_hits:
            from_pairs = sorted({(l.group_key, l.kpi_key) for l in old_hits})
            to_pairs = sorted({p.series for p in new_hits if p.series}) or from_pairs
            out.append(_make_candidate_rel(
                company_id, view, "BASIS_CHANGE", from_pairs, to_pairs, cited, effective,
                rationale="issuer statement describes a reporting-basis change or comparative recast",
                measure=new_hits[0].discovery.measure if new_hits else None,
                subject_kind=new_hits[0].discovery.entity_kind if new_hits else None,
                old_label=next(iter(old_hits[0].labels), None),
                new_label=new_hits[0].discovery.label if new_hits else None,
                basis_of=basis_of,
                structure="recast",
            ))
        # 7. SAME: explicit continuity statement
        elif (purpose == "continuity" or _CONTINUITY_RE.search(text)) and old_hits:
            from_pairs = sorted({(l.group_key, l.kpi_key) for l in old_hits})
            out.append(_make_candidate_rel(
                company_id, view, "SAME", from_pairs, from_pairs, cited, effective,
                rationale="issuer statement confirms continuity without change",
                old_label=next(iter(old_hits[0].labels), None),
                new_label=next(iter(old_hits[0].labels), None),
                basis_of=basis_of,
            ))

    # 8. DISCONTINUED: ended known lines without a matched successor transition
    for group, ended_keys in sorted(ended_by_group.items()):
        for line in known.groups().get(group, []):
            pair = (line.group_key, line.kpi_key)
            if pair in matched_gone:
                continue
            if line.kpi_key in ended_keys or any(normalized(lbl) in ended_keys for lbl in line.labels):
                out.append(_make_candidate_rel(
                    company_id, view, "DISCONTINUED", [pair], [], reopened_quotes[:1], effective,
                    rationale="known line ended in current filing structure without a matched successor",
                    old_label=next(iter(line.labels), None),
                    basis_of=basis_of,
                ))
                matched_gone.add(pair)

    # 9. NEW: newly established discoveries without a matched predecessor transition
    for plan in plans:
        if plan.state == "established" and plan.series and plan.series not in matched_new:
            d = plan.discovery
            out.append(_make_candidate_rel(
                company_id, view, "NEW", [], [plan.series], [], effective,
                rationale="newly established discovery with no matched predecessor series",
                measure=d.measure,
                subject_kind=d.entity_kind,
                new_label=d.label,
                basis_of=basis_of,
            ))

    # Held individual discoveries (never dropped silently)
    held_discoveries = [
        {
            "candidate_id": plan.discovery.candidate_id,
            "kind": plan.discovery.kind,
            "label": plan.discovery.label,
            "group_key": plan.discovery.group_key,
            "measure": plan.discovery.measure,
            "subject_kind": plan.discovery.entity_kind,
            "reason": plan.reason or "; ".join(plan.discovery.reasons),
            "status": plan.state,
        }
        for plan in plans
        if plan.state == "held" or plan.discovery.status == "held"
    ]
    return out, extra_quotes, extra_docs, held_discoveries


def persist_lifecycle_states(control, company_id: str, job: str, report, document, *, enabled: bool) -> None:
    """Plane 3 persistence: ONLY when QUOTIVA_MAPPING_LIFECYCLE_PERSIST=1, and ONLY persistent mapping states
    (`quarantine`/`incompatible`/`retired`); operational `retry`/`temporary_hold`, `keep_active`, `not_applicable`,
    and `owner_spec_safe_hold` are NEVER persisted."""
    if not enabled:
        return
    import json
    from ..ops.control import ControlError
    from ..ops.publication import operation_id, publish_payload

    batch = [
        {"mapping_id": item["mapping_id"], "state": item["target_state"], "reason": str(item.get("reason") or "")[:500]}
        for item in report.lifecycle_actions
        if item.get("target_state") in PERSISTENT_LIFECYCLE_STATES
    ]
    if not batch:
        return
    request = {
        "contract_version": 3,
        "operation_id": operation_id(control.run_id or "", f"{job}:lifecycle", document.accession,
                                     json.dumps(batch, sort_keys=True, default=str)),
        "actor": {"kind": "extractor", "ref": f"pipeline-v2:{job}"},
        "mapping_states": batch,
    }
    try:
        answer = control.call("publish", **publish_payload(request))
        result = (answer or {}).get("result") or {}
        report.lifecycle_persisted.extend(batch)
        report.publications.append({"what": "lifecycle", "status": "sent", "outcome": result.get("outcome"),
                                    "states": len(batch)})
    except ControlError as error:
        report.publications.append({"what": "lifecycle", "status": "refused", "reason": str(error)[:600]})


def discovered_place_mapping(company_id: str, discovery, row: dict, document, unit_fields: dict, **binding):
    """A tagged discovery's own place as a candidate `MappingRecord`, propagating actual unit/currency/descriptor
    and period semantics from the discovery reading."""
    from datetime import date
    from ..mappings.record import MappingRecord, locator_of, unit_of
    from ..owner.resolve import ONE, resolve_xbrl
    from ..owner.sources import XbrlSource
    from ..owner.validate import check

    signature = discovery.signature or {}
    if signature.get("source") != "xbrl" or not signature.get("concept"):
        return None, "no tagged place"
    source = XbrlSource(concepts=[signature["concept"]], members=dict(signature.get("members") or {}),
                        ignore=["OperatingSegmentsMember"])
    end = date.fromisoformat(str(row["period_end"])[:10])
    sem = unit_fields.get("period_semantics") or "quarter"
    duration = {"year": "fy", "half": "half", "nine_months": "ytd", "ytd": "ytd"}.get(sem, "quarter")
    got = resolve_xbrl(document.inline_facts, source, end, duration)
    if got.status != ONE or float(got.value) != float(row["value"]):
        return None, f"its tagged place re-reads {got.status}: {got.reason}"
    if problems := check(row, source, got):
        return None, "; ".join(problems)
    prefixes = {f.concept: f.row["xbrl_fact"].concept.split(":")[0] for f in document.inline_facts
                if isinstance(f.row, dict) and f.row.get("xbrl_fact") is not None}
    locator = locator_of(source, "report", prefixes)
    unit_val = unit_fields.get("currency") or unit_fields.get("unit") or unit_of(source, row.get("currency"))
    if unit_val == "currency":
        unit_val = unit_fields.get("currency") or unit_of(source, row.get("currency"))
    return MappingRecord(company_id, binding["metric_key"], row["group_key"], row["kpi_key"],
                         binding["definition_ref"], binding["basis_ref"], "xbrl", locator, ("10-Q", "10-K"),
                         sem, unit_val, None, binding["effective_from"], None, 1, None, binding["evidence_ids"],
                         "candidate", unit_descriptor=unit_fields.get("unit_descriptor"),
                         context={"from": {"accession": document.accession, "discovery": discovery.candidate_id}}), ""


def classify_refresh_outcome(reason: str, *, mapping: dict, document_parsed: bool, reliability_context: dict | None):
    """Distinguish all 5 refresh failure outcomes (FDT-S4, CRI-02):
    `not_applicable`, `transient_operational`, `reliability_faithful`, `owner_spec_contradiction`, `extraction_mismatch`.
    """
    low = (reason or "").strip().lower()
    if any(tok in low for tok in _NOT_APPLICABLE_HINTS):
        return {
            "category": "not_applicable",
            "disposition": "not_applicable",
            "target_state": None,
            "preserve_owner_spec": True,
            "persist_mapping_state": False,
        }
    if any(tok in low for tok in _TRANSIENT_HINTS):
        code = "network_timeout"
    elif not document_parsed and mapping.get("source_kind") in ("table", "text"):
        code = "document_unreadable"
    elif any(tok in low for tok in _HOLD_HINTS):
        code = "document_unreadable"
    elif reliability_context and str(reliability_context.get("reliability_status") or "") in (
        "subject_to_non_reliance", "restated_authoritative"
    ):
        code = "issuer_restatement"
    else:
        code = "value_mismatch"
    clf = classify_mapping_failure(
        code,
        origin=str(mapping.get("origin") or "extractor"),
        reliability_context=reliability_context,
        detail=reason or "",
    )
    return {
        "category": clf.category,
        "disposition": clf.disposition,
        "target_state": clf.target_state,
        "preserve_owner_spec": clf.preserve_owner_spec,
        "persist_mapping_state": clf.target_state in PERSISTENT_LIFECYCLE_STATES,
    }
