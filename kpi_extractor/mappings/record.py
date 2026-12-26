"""A source mapping bound to registry identity (Quotiva V2 Phase 3, Workstream G §11.1), in the owner mapping format.

There is one mapping format: the owner line sources of owner/sources.py (`XbrlSource`, `TableSource`, `TextSource`). A
`MappingRecord` is one of those sources (its `locator`, the source's own JSON plus the few fields the backend checks) with
what the registry needs to know where it belongs and when it applies:

    metric / series     metric_key (registry.metrics), group_key + kpi_key (the series linked to it)
    definition, basis   definition_ref, basis_ref: a mapping never runs on across a changed definition or basis
    source kind         xbrl | table | text, and `side` in the locator (release, report, interim)
    locator / anchor    the owner source JSON (+ concept QName, row_label, anchor/pattern for the backend's checks)
    filing types        8-K for a release, 10-Q/10-K for a report, 6-K for an interim report (or as given)
    period semantics    quarter | half | nine_months | year | instant | ytd
    unit and scale      USD / count / percent ...; scale as a power of ten (6: "in millions")
    effective scope     effective_from / effective_to ({fiscal_year, fiscal_period}; None is open)
    version, fingerprint `version`; `mapping_id` = registry.mapping_id_of (fingerprint.py)
    evidence            evidence_ids: issuer quotations or observation evidence the backend holds
    verification state  `state`: candidate, replay_validated, test_active, active, quarantine, incompatible, retired

An owner spec line converts with its Phase 2 fingerprint kept (`owner_mapping_ref`, publication.owner_mapping_ref), so
the registry record and the V1 line stay one mapping. Applicability is the backend's `registry.mapping_applies`, mirrored
client-side by `registry.view.RegistryView.mapping_applies`: the series' link, definition and basis for the period must
be the mapping's, never its name alone."""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

from ..domain.units import unit_descriptor_problem
from ..owner.sources import LineMapping, TableSource, TextSource, XbrlSource
from .fingerprint import mapping_id_of, owner_mapping_ref

SOURCE_KINDS = ("xbrl", "table", "text")
STATES = ("candidate", "replay_validated", "test_active", "active", "quarantine", "incompatible", "retired")
APPLYING = ("active", "test_active")
PERIOD_SEMANTICS = ("quarter", "half", "nine_months", "year", "instant", "ytd", "transition_stub", "custom_duration")
SIDE_FILINGS = {"release": ("8-K",), "report": ("10-Q", "10-K"), "interim": ("6-K",)}
# Locator fields the backend's checks need beside the owner source JSON; dropped again to rebuild the owner source.
_EXTRA = ("side", "concept", "row_label", "pattern", "heading", "section_path")
_TEXT_RULE = ("kind", "schema_version", "document", "phrase", "sentence", "number", "unit_words", "unit", "sign",
              "period_words", "period_scope", "direction_words", "provenance")


class MappingError(ValueError):
    pass


def scale_exponent(scale: float | None) -> int | None:
    """6 for 1e6; None for 1 (no scale) or a factor that is not a power of ten."""
    if not scale or scale == 1:
        return None
    exponent = round(math.log10(scale))
    return exponent if math.isclose(10 ** exponent, scale) else None


def _qname(concept: str, prefixes: dict[str, str] | None) -> str | None:
    if ":" in concept:
        return concept
    prefix = (prefixes or {}).get(concept)
    return f"{prefix}:{concept}" if prefix else None


def locator_of(source, side: str, prefixes: dict[str, str] | None = None) -> dict:
    """The registry locator of an owner source: its own JSON, the side it is read on and the backend's check fields."""
    if isinstance(source, XbrlSource):
        concept = _qname(source.concepts[0], prefixes)
        if concept is None:
            raise MappingError(f"the XBRL concept {source.concepts[0]!r} has no known namespace prefix")
        return {**source.model_dump(mode="json"), "side": side, "concept": concept}
    if isinstance(source, TableSource):
        return {**source.model_dump(mode="json"), "side": side, "row_label": source.row}
    if isinstance(source, TextSource):
        if source.patterns:
            raise MappingError("a sentence read by patterns has no registry locator: the registry checks a phrase")
        rule = source.model_dump(mode="json", include=set(_TEXT_RULE))
        if not source.direction_words:      # additive: a rule without it keeps its locator, and so its mapping id
            rule.pop("direction_words")
        return {**rule, "side": side, "anchor": " ".join(source.phrase), "pattern": source.sentence or r"\d"}
    raise MappingError(f"not an owner source: {type(source).__name__}")


def source_of(locator: dict):
    """The owner source a registry locator reads with (the same readers as the owner refresh), or MappingError."""
    body = {key: value for key, value in locator.items() if key not in _EXTRA}
    kind = body.get("kind")
    try:
        if kind == "xbrl":
            return XbrlSource.model_validate(body)
        if kind == "table":
            return TableSource.model_validate(body)
        if kind == "text":   # its `anchor` is the backend's check field (the phrase); a table's is the owner field itself
            return TextSource.model_validate({key: value for key, value in body.items() if key != "anchor"})
    except Exception as error:  # pydantic's ValidationError, KeyError
        raise MappingError(f"the locator is no owner source: {str(error).splitlines()[0][:160]}") from error
    raise MappingError(f"unknown source kind {kind!r}")


def unit_of(source, currency: str | None) -> str:
    unit = getattr(source, "unit", "amount")
    if isinstance(source, XbrlSource):
        unit = "percent" if source.scale == 100 else "amount"
    return {"count": "count", "percent": "percent"}.get(unit, currency or "amount")


@dataclass(frozen=True)
class MappingRecord:
    company_id: str
    metric_key: str
    group_key: str
    kpi_key: str
    definition_ref: str
    basis_ref: str
    source_kind: str
    locator: dict
    filing_types: tuple[str, ...]
    period_semantics: str
    unit: str
    scale: int | None = None
    effective_from: dict | None = None
    effective_to: dict | None = None
    version: int = 1
    owner_mapping_ref: str | None = None
    evidence_ids: tuple[str, ...] = ()
    state: str | None = None
    metric_id: str | None = None
    context: dict = field(default_factory=dict, compare=False)   # what the candidate was generated from (never hashed)
    unit_descriptor: dict | None = None

    def __post_init__(self):
        if self.source_kind not in SOURCE_KINDS:
            raise MappingError(f"source_kind {self.source_kind!r} is not one of {SOURCE_KINDS}")
        if self.period_semantics not in PERIOD_SEMANTICS:
            raise MappingError(f"period_semantics {self.period_semantics!r} is not one of {PERIOD_SEMANTICS}")
        if self.state is not None and self.state not in STATES:
            raise MappingError(f"state {self.state!r} is not one of {STATES}")
        if not self.filing_types:
            raise MappingError("a mapping names the filing types it reads")
        if self.locator.get("kind") != self.source_kind:
            raise MappingError("the locator's kind is not the mapping's source kind")
        if self.unit_descriptor is not None:
            if problem := unit_descriptor_problem(self.unit_descriptor):
                raise MappingError(f"invalid unit_descriptor: {problem}")
        source_of(self.locator)   # the locator must be a readable owner source

    @property
    def line(self) -> str:
        return f"{self.group_key}.{self.kpi_key}"

    @property
    def side(self) -> str:
        return self.locator.get("side") or "report"

    def section(self) -> dict:
        """The backend `source_mappings` item (publication request, registry section)."""
        out = {"company_id": self.company_id, "metric_key": self.metric_key, "group_key": self.group_key,
               "kpi_key": self.kpi_key, "definition_ref": self.definition_ref, "basis_ref": self.basis_ref,
               "source_kind": self.source_kind, "locator": self.locator, "filing_types": list(self.filing_types),
               "period_semantics": self.period_semantics, "unit": self.unit, "version": self.version,
               "evidence_ids": list(self.evidence_ids)}
        for name in ("scale", "effective_from", "effective_to", "owner_mapping_ref", "unit_descriptor"):
            if getattr(self, name) is not None:
                out[name] = getattr(self, name)
        return out

    @property
    def mapping_id(self) -> str:
        return mapping_id_of(self.section())

    def owner_source(self):
        return source_of(self.locator)

    def with_state(self, state: str) -> "MappingRecord":
        return replace(self, state=state)

    @classmethod
    def from_view(cls, item: dict, metric_key: str, company_id: str) -> "MappingRecord":
        """A mapping as `registry.company_view` lists it (its latest state included)."""
        return cls(company_id, metric_key, item["group_key"], item["kpi_key"], item["definition_ref"], item["basis_ref"],
                   item["source_kind"], item["locator"], tuple(item["filing_types"]), item["period_semantics"], item["unit"],
                   item.get("scale"), item.get("effective_from"), item.get("effective_to"), item.get("version") or 1,
                   item.get("owner_mapping_ref"), (), item.get("state"), item.get("metric_id"),
                   unit_descriptor=item.get("unit_descriptor"))

    def view_item(self) -> dict:
        """This mapping as `registry.company_view` would list it (for an offline view)."""
        return {"mapping_id": self.mapping_id, "metric_id": self.metric_id, **{k: v for k, v in self.section().items()
                if k not in ("company_id", "metric_key", "evidence_ids")}, "scale": self.scale,
                "effective_from": self.effective_from, "effective_to": self.effective_to,
                "owner_mapping_ref": self.owner_mapping_ref,
                **({"unit_descriptor": self.unit_descriptor} if self.unit_descriptor is not None else {}),
                "origin": "owner_spec" if self.owner_mapping_ref else "candidate", "state": self.state}


def from_owner_line(company_id: str, line: str, mapping: LineMapping, *, metric_key: str, definition_ref: str,
                    basis_ref: str, spec_version: int | None = None, stored_line: dict | None = None,
                    currency: str | None = None, prefixes: dict[str, str] | None = None, period_semantics: str = "quarter",
                    effective_from: dict | None = None, effective_to: dict | None = None,
                    evidence_ids: tuple[str, ...] = ()) -> tuple[list[MappingRecord], list[str]]:
    """The registry records of one owner spec line (one per side it is read on) and the sides it could not convert (why).
    With the stored line JSON and spec version, each keeps the line's Phase 2 fingerprint as `owner_mapping_ref`."""
    group, kpi = line.split(".", 1)
    ref = owner_mapping_ref(spec_version, line, stored_line) if spec_version is not None and stored_line is not None else None
    records, skipped = [], []
    sides = [("release", mapping.release), ("report", mapping.report), ("interim", mapping.interim)]
    if mapping.text is not None:
        sides.append(("text", mapping.text))
    for side, source in sides:
        if source is None:
            continue
        try:
            locator = locator_of(source, mapping.text.document if side == "text" else side, prefixes)
        except MappingError as error:
            skipped.append(f"{line} {side}: {error}")
            continue
        semantics = "instant" if (mapping.balance or getattr(source, "instant", False)) and period_semantics == "quarter" \
            else period_semantics
        filings = SIDE_FILINGS.get(locator["side"], ("10-Q", "10-K"))
        records.append(MappingRecord(company_id, metric_key, group, kpi, definition_ref, basis_ref, source.kind, locator,
                                     filings, semantics, unit_of(source, currency),
                                     scale_exponent(getattr(source, "scale", None)), effective_from, effective_to, 1, ref,
                                     tuple(evidence_ids)))
    return records, skipped
