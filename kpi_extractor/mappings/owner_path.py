"""The owner-built refresh resolved through the registry: a SEPARATELY GATED local development path (Workstream G §11.5).

Production is unchanged: `OwnerRefresh` reads each line from the owner spec's sources (business_kpi_specs.sources), under
`NoAi` (owner/guard.py), and this module is never imported unless a caller passes a registry resolution AND the
environment sets QUOTIVA_REGISTRY_DEV_PATH=1 (`registry_dev_enabled`). Nothing in production does either.

With it on, each owner line is read only through the registry's mappings for its series (`resolve_owner_sources`):
- a known owner mapping resolves when the registry lists it for the series, applicable to the period
  (registry.mapping_applies: active or test_active, in its window, the series' metric, definition and basis), and its
  Phase 2 fingerprint (`owner_mapping_ref`) is the current spec line's: the line is read from it, exactly as before;
- a line with no applicable mapping, or with two that read different places on one side, stays held: it goes to the
  hand-reading queue with the reason, never guessed;
- an owner mapping is never overwritten: a candidate (test_active) that reads another place on a side an applicable owner
  mapping covers is reported as a conflict and not used; owner-decided rows stay as the refresh always leaves them;
- a model-assisted proposal (`ModelProposal`, an interface only: no model is called here) is a locator, never code or a
  value, and enters the same boundary as any candidate (candidates.py, replay.py): it is never read before it passes;
- discovery of new metrics (`independent_discovery`) reads the filing against the spec's own sources, whatever the owner
  mappings' outcome: a held owner line neither hides a new member nor is taken for one.
Enabling AI fallback for owner-built companies, and any production rollout, are Phase 4 (validation and Release
Acceptance); this path is for local development only."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date

from ..owner.resolve import Fact, new_members
from ..owner.sources import LineMapping, OwnerSources, TableSource, TextSource, XbrlSource
from ..registry.view import RegistryView
from .fingerprint import jsonb_text, owner_mapping_ref
from .record import MappingError, source_of

FLAG = "QUOTIVA_REGISTRY_DEV_PATH"
_SIDES = ("release", "report", "interim")


class RegistryPathDisabled(RuntimeError):
    pass


def registry_dev_enabled(env=None) -> bool:
    return (os.environ if env is None else env).get(FLAG) == "1"


@dataclass(frozen=True)
class RegistryResolution:
    """What the gated path resolves against: the company's registry view, the period the run reads, and the owner spec's
    version and stored lines (to compare Phase 2 fingerprints)."""
    view: RegistryView
    period: dict                                # {"fiscal_year", "fiscal_period"}
    spec_version: int | None = None
    stored_lines: dict = field(default_factory=dict)


@dataclass
class Resolved:
    sources: OwnerSources
    held: dict[str, str] = field(default_factory=dict)          # line -> why it goes to the hand queue
    resolved: dict[str, list[str]] = field(default_factory=dict)  # line -> the mapping IDs it is read through
    conflicts: dict[str, str] = field(default_factory=dict)     # line -> a candidate that would have replaced the owner's


def _place(source) -> str:
    """What a source reads, as one comparable text (its JSON without who chose it or its replay)."""
    return jsonb_text(source.model_dump(mode="json", exclude={"provenance", "replay", "enabled"}))


def resolve_owner_sources(sources: OwnerSources, resolution: RegistryResolution, env=None) -> Resolved:
    """The spec's sources as the registry resolves them for the period; lines that do not resolve keep only a `hand`
    reason (the hand-reading queue). Raises unless the development path is switched on."""
    if not registry_dev_enabled(env):
        raise RegistryPathDisabled(f"the registry owner path is a local development path: set {FLAG}=1")
    view, period = resolution.view, resolution.period
    out = Resolved(OwnerSources(version=sources.version, groups=sources.groups, derived_from=sources.derived_from))
    lines: dict[str, LineMapping] = {}
    for key, line in sources.lines.items():
        group, kpi = key.split(".", 1)
        if line.release is None and line.report is None and line.interim is None and line.text is None:
            lines[key] = line          # read by hand in the spec already: nothing for the registry to resolve
            continue
        mine = [m for m in view.mappings if (m["group_key"], m["kpi_key"]) == (group, kpi)]
        why_not = {m["mapping_id"]: view.mapping_applies(m, period) for m in mine}
        applying = [m for m in mine if why_not[m["mapping_id"]] is None]
        expected_ref = (owner_mapping_ref(resolution.spec_version, key, resolution.stored_lines[key])
                        if resolution.spec_version is not None and key in resolution.stored_lines else None)
        chosen: dict[str, object] = {}
        used: list[str] = []
        problem = None
        for side in (*_SIDES, "text"):
            on_side = [m for m in applying if (m["locator"].get("side") if m["source_kind"] != "text" else "text") == side
                       or (side == "text" and m["source_kind"] == "text")]
            owners = [m for m in on_side if m.get("origin") == "owner_spec"]
            if expected_ref is not None:
                stale = [m for m in owners if m.get("owner_mapping_ref") != expected_ref]
                if stale:
                    problem = (f"the registry's owner mapping {stale[0]['mapping_id']} is of another spec revision "
                               f"({stale[0].get('owner_mapping_ref')}, the spec's line is {expected_ref})")
                    break
            pool = owners or on_side
            try:
                places = {_place(source_of(m["locator"])): m for m in pool}
            except MappingError as error:
                problem = f"a registry mapping cannot be read: {error}"
                break
            if len(places) > 1:
                problem = f"{len(places)} applicable mappings read different places on the {side} side: ambiguous"
                break
            if owners:
                others = [m for m in on_side if m.get("origin") != "owner_spec"
                          and _place(source_of(m["locator"])) not in places]
                if others:
                    out.conflicts[key] = (f"candidate {others[0]['mapping_id']} reads another place than the owner's "
                                          f"mapping on the {side} side: not used (owner mappings are never overwritten)")
            if places:
                mapping = next(iter(places.values()))
                chosen[side] = source_of(mapping["locator"])
                used.append(mapping["mapping_id"])
        if problem is None and not chosen:
            reasons = sorted({why for why in why_not.values() if why}) or ["the registry records no mapping for this series"]
            problem = "no registry mapping applies: " + "; ".join(reasons)
        if problem is None and "text" in chosen:
            stored = line.text
            if stored is None or not stored.enabled or _place(stored) != _place(chosen["text"]):
                problem = "a sentence mapping is read only through the owner spec's enabled rule of the same place"
            else:
                chosen["text"] = stored
        if problem is not None:
            out.held[key] = problem
            lines[key] = LineMapping(hand=f"registry: {problem}", balance=line.balance, named=line.named)
            continue
        lines[key] = LineMapping(release=chosen.get("release"), report=chosen.get("report"), interim=chosen.get("interim"),
                                 text=chosen.get("text"), balance=line.balance, named=line.named)
        out.resolved[key] = used
    out.sources = OwnerSources(version=sources.version, lines=lines, groups=sources.groups, derived_from=sources.derived_from)
    return out


@dataclass(frozen=True)
class ModelProposal:
    """A model-assisted proposal of where a line's figure is: a locator in the owner source format, with the model's
    proposal ID. It is never code, never a value, and never applies by itself."""
    proposal_id: str
    line: str
    locator: dict


def proposal_candidate(proposal: ModelProposal, reading, *, company_id: str, metric_key: str, definition_ref: str,
                       basis_ref: str):
    """A model's proposal through the same validation boundary as every candidate: its locator must be an owner source
    (a bounded reader), and re-reading the verified figure with it must give exactly that figure and pass the line's
    checks. The result is a `candidate` at most; replay.py and the registry's states decide the rest."""
    from .candidates import CandidateResult
    from .record import MappingRecord, scale_exponent, unit_of
    from .candidates import period_semantics
    from ..owner.derive import _resolves
    from ..owner.validate import check
    from ..owner.resolve import ONE, resolve_table, resolve_xbrl

    try:
        source = source_of(proposal.locator)
    except MappingError as error:
        return CandidateResult(None, f"the proposal is no bounded owner source: {error}")
    if proposal.line != f"{reading.row['group_key']}.{reading.row['kpi_key']}":
        return CandidateResult(None, "the proposal is for another line than the reading")
    if isinstance(source, TextSource):
        return CandidateResult(None, "a sentence proposal is checked through the text replay (owner/text_source.py)")
    duration = {"FY": "fy", "H1": "half", "H2": "half"}.get(reading.row["fiscal_period"], "quarter")
    got = (resolve_xbrl(reading.facts or [], source, reading.end, duration) if isinstance(source, XbrlSource)
           else resolve_table(reading.document, source, reading.end, duration))
    problems = check(reading.row, source, got, reading.document if isinstance(source, TableSource) else None) \
        if got.status == ONE else [f"it reads no single figure: {got.reason}"]
    if problems or _resolves(source, reading.evidence()) is not True:
        return CandidateResult(None, "; ".join(problems) or "it does not give the verified figure")
    record = MappingRecord(company_id, metric_key, reading.row["group_key"], reading.row["kpi_key"], definition_ref, basis_ref,
                           source.kind, {**proposal.locator, "side": reading.side}, ("8-K",) if reading.side == "release"
                           else ("10-Q", "10-K"), period_semantics(reading.row["fiscal_period"]),
                           unit_of(source, reading.row.get("currency")), scale_exponent(getattr(source, "scale", None)),
                           state="candidate", context={"proposal": proposal.proposal_id})
    return CandidateResult(record)


def independent_discovery(sources: OwnerSources, facts: list[Fact] | None, end: date, duration: str) -> list[dict]:
    """New members the filing tags on the spec lines' own concepts and axes (owner/resolve.py `new_members`), as
    registry `candidates` signatures. Read against the SPEC's sources, not the registry-resolved ones: an owner line held
    by the registry path neither hides a new member nor becomes one."""
    out = []
    for group in sorted({key.split(".", 1)[0] for key in sources.lines}):
        mapped = [line.report for key, line in sources.lines.items()
                  if key.startswith(group + ".") and isinstance(line.report, XbrlSource)]
        for member in new_members(facts or [], mapped, sources.group(group).known_members, end, duration):
            out.append({"kind": "new_member", "signature": {"group_key": group, "member": member}})
    return out
