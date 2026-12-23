"""Lookups over one company's registry, as `l5_registry` (public.l5_registry_extractor) returns it: entities, metrics,
names (aliases), live series links, live relationships, definitions and bases with their terms, source mappings with
their latest state, candidates and what awaits re-evaluation. Read-only; it never decides identity."""
from __future__ import annotations

from dataclasses import dataclass, field

from ..domain.periods import parse_fiscal_year_parts, window_applies_to_period

CONTINUOUS = frozenset({"SAME", "RENAMED"})
SEPARATE = frozenset({"BASIS_CHANGE", "REDEFINED", "SPLIT", "MERGED", "RECLASSIFIED", "NEW", "DISCONTINUED"})
TYPES = CONTINUOUS | SEPARATE | {"UNCERTAIN"}

_RANK = {"Q1": 1, "H1": 2, "Q2": 2, "Q3": 3, "9M": 3, "Q4": 4, "H2": 4, "FY": 4}


def period_rank(period: dict | None) -> tuple[int, str, int] | None:
    """Non-truncating fiscal period sort tuple: `(year, suffix, 1-4)` (never silently truncates `'2026T'` -> `2026`)."""
    if not period:
        return None
    year_num, suffix = parse_fiscal_year_parts(period.get("fiscal_year"))
    if year_num is None:
        return None
    return year_num, suffix, _RANK.get(period.get("fiscal_period") or "", 4)


def covers(start: dict | None, end: dict | None, period: dict) -> bool:
    """Financial applicability window (`window_applies_to_period(..., mode='exact_full')`)."""
    return window_applies_to_period(start, end, period, mode="exact_full")


@dataclass
class RegistryView:
    company_id: str
    entities: list[dict] = field(default_factory=list)
    metrics: list[dict] = field(default_factory=list)
    names: list[dict] = field(default_factory=list)
    links: list[dict] = field(default_factory=list)
    relationships: list[dict] = field(default_factory=list)
    definitions: list[dict] = field(default_factory=list)
    bases: list[dict] = field(default_factory=list)
    mappings: list[dict] = field(default_factory=list)
    candidates: list[dict] = field(default_factory=list)
    unresolved: dict = field(default_factory=dict)
    analytical_groups: list[dict] = field(default_factory=list)
    entity_annotations: list[dict] = field(default_factory=list)
    entity_hierarchy_edges: list[dict] = field(default_factory=list)
    analytical_group_constraints: list[dict] = field(default_factory=list)
    framework_parents: list[dict] = field(default_factory=list)
    classification_assertions: list[dict] = field(default_factory=list)
    reliability_by_series: dict = field(default_factory=dict)
    analytical_defaults: list[dict] = field(default_factory=list)

    @classmethod
    def of(cls, company: dict) -> "RegistryView":
        list_keys = ("entities", "metrics", "names", "links", "relationships", "definitions", "bases", "mappings",
                     "candidates", "analytical_groups", "entity_annotations", "entity_hierarchy_edges",
                     "analytical_group_constraints", "framework_parents", "classification_assertions",
                     "analytical_defaults")
        return cls(company["company_id"], **{key: company.get(key) or [] for key in list_keys},
                   unresolved=company.get("unresolved") or {},
                   reliability_by_series=dict(company.get("reliability_by_series") or {}))

    @classmethod
    def from_answer(cls, answer: dict | None) -> dict[str, "RegistryView"]:
        """{company_id: view} from the `l5_registry` answer (`{"companies": [company_view, …]}`)."""
        answer = (answer or {}).get("result", answer or {})
        return {company["company_id"]: cls.of(company) for company in answer.get("companies") or []}

    # --- identities -----------------------------------------------------------------------------------------------
    def metric(self, metric_id: str) -> dict | None:
        return next((m for m in self.metrics if m["metric_id"] == metric_id), None)

    def entity(self, entity_id: str | None) -> dict | None:
        return next((e for e in self.entities if e["entity_id"] == entity_id), None) if entity_id else None

    def analytical_group(self, ag_id: str) -> dict | None:
        return next((g for g in self.analytical_groups if g.get("analytical_group_id") == ag_id), None)

    @staticmethod
    def _latest_live(items: list[dict], id_key: str, supersedes_key: str, period: dict | None) -> dict | None:
        reversed_ids = {item["reverses"] for item in items if item.get("reverses")}
        superseded_ids = {
            item[supersedes_key]
            for item in items
            if item.get("reverses") is None
            and item.get(id_key) not in reversed_ids
            and item.get(supersedes_key)
        }
        retired = reversed_ids | superseded_ids
        live = [
            (idx, item)
            for idx, item in enumerate(items)
            if item.get("reverses") is None
            and item.get(id_key) not in retired
            and (period is None or covers(item.get("effective_from"), item.get("effective_to"), period))
        ]
        if not live:
            return None
        return max(live, key=lambda pair: (pair[1].get("feed_seq") or 0, pair[1].get("seq") or 0, pair[0]))[1]

    def entity_parent_of(self, entity_id: str, period: dict | None = None) -> str | None:
        """Latest live parent entity from `entity_hierarchy_edges` (for `period`), falling back to `entities.parent_entity_id`."""
        matching = [e for e in self.entity_hierarchy_edges if e.get("child_entity_id") == entity_id]
        edge = self._latest_live(matching, "edge_id", "supersedes_edge_id", period)
        if edge is not None:
            return edge.get("parent_entity_id")
        ent = self.entity(entity_id)
        return ent.get("parent_entity_id") if ent else None

    def group_constraint_of(self, ag_id: str, period: dict | None = None) -> dict | None:
        """Latest live constraint from `analytical_group_constraints` (for `period`), falling back to `analytical_groups`."""
        matching = [c for c in self.analytical_group_constraints if c.get("analytical_group_id") == ag_id]
        constraint = self._latest_live(matching, "constraint_id", "supersedes_constraint_id", period)
        return constraint if constraint is not None else self.analytical_group(ag_id)

    def framework_parent_of(self, basis_ref: str, period: dict | None = None) -> dict | None:
        """Latest live `framework_parents` entry for `basis_ref` (and optional `period`)."""
        matching = [p for p in self.framework_parents if p.get("basis_ref") == basis_ref]
        return self._latest_live(matching, "record_id", "supersedes_record_id", period)

    def links_of(self, group_key: str, kpi_key: str, period: dict | None = None) -> list[dict]:
        """The series' live links (for the period when given), established ones first."""
        found = [l for l in self.links if (l["group_key"], l["kpi_key"]) == (group_key, kpi_key)
                 and (period is None or covers(l.get("effective_from"), l.get("effective_to"), period))]
        return sorted(found, key=lambda l: l["status"] != "established")

    def metric_of(self, group_key: str, kpi_key: str, period: dict | None = None) -> str | None:
        links = self.links_of(group_key, kpi_key, period)
        return links[0]["metric_id"] if links else None

    def series_of_metric(self, metric_id: str) -> list[tuple[str, str]]:
        return sorted({(l["group_key"], l["kpi_key"]) for l in self.links if l["metric_id"] == metric_id})

    def measures_of_entity(self, entity_id: str) -> list[dict]:
        """Every metric of an entity: what a scope change of the entity puts under review (cross-measure consistency)."""
        return [m for m in self.metrics if m.get("entity_id") == entity_id]

    def aliases(self, subject_id: str) -> list[str]:
        return sorted({n["name"] for n in self.names if n["subject_id"] == subject_id})

    def find_by_name(self, name: str) -> list[dict]:
        """Names (aliases) equal to `name`, ignoring case and spacing: candidates, never identity."""
        wanted = " ".join(name.lower().split())
        return [n for n in self.names if " ".join(n["name"].lower().split()) == wanted]

    # --- relationships and certainty ------------------------------------------------------------------------------
    def relationships_of(self, group_key: str, kpi_key: str, period: dict | None = None) -> list[dict]:
        """The series' live relationships in recording order (the batch's feed_seq, then the record's seq in it: the
        backend's authoritative order, never the ID); only those whose window covers `period` when given."""
        series = {"group_key": group_key, "kpi_key": kpi_key}
        named = [r for r in self.relationships if series in (r.get("from_series") or []) + (r.get("to_series") or [])
                 and (period is None or covers(r.get("effective_from"), r.get("effective_to"), period))]
        return sorted(named, key=lambda r: (r.get("feed_seq") or 0, r.get("seq") or 0))

    @staticmethod
    def relationship_documents(relationship: dict) -> set[str]:
        """The documents a relationship's quotations cite (`evidence_documents`, when the read gives them): its source
        scope. Empty when unknown, so nothing is continued on a scope the extractor cannot see."""
        return set(relationship.get("evidence_documents") or [])

    def certainty(self, group_key: str, kpi_key: str, period: dict | None = None) -> str:
        """contracts §3.4 as registry.certainty derives it: for `period`, the latest decision covering it; without a
        period, a summary over all decisions (never authority for a particular reading)."""
        named = self.relationships_of(group_key, kpi_key, period)
        if named:
            last = named[-1]
            if last["type"] == "UNCERTAIN":
                return "uncertain"
            return "provisional" if last.get("decided_by") == "legacy" else "resolved"
        if any(l["status"] == "provisional" for l in self.links_of(group_key, kpi_key, period)):
            return "provisional"
        return "resolved"

    def verification(self, group_key: str, kpi_key: str, period: dict | None = None) -> str:
        """What the registry proves about the series (registry.verification): verified (an established link),
        provisional, structural (the legacy attachment, semantically unverified) or unlinked. Separate from certainty."""
        links = self.links_of(group_key, kpi_key, period)
        if not links:
            return "unlinked"
        return "verified" if links[0]["status"] == "established" else links[0]["status"]

    def reliability_for(self, group_key: str, kpi_key: str, period: dict | None = None, *,
                        basis_ref: str | None = None) -> dict | None:
        """Return ONLY the period-scoped (and optional basis-scoped) reliability entry for `(group_key, kpi_key, period)`.

        Prevents historical non-reliance (e.g. FY2018) from tainting unrelated later periods (e.g. FY2025).
        """
        key = f"{group_key}.{kpi_key}"
        raw = self.reliability_by_series.get(key)
        if raw is None and isinstance(self.unresolved, dict):
            rel_map = self.unresolved.get("reliability")
            if isinstance(rel_map, dict):
                raw = rel_map.get(key)
        if raw is None:
            return None

        def _entry_matches(entry: dict) -> bool:
            if basis_ref and entry.get("basis_ref") and str(entry["basis_ref"]) != str(basis_ref):
                return False
            if not period:
                return False
            fpid = period.get("financial_period_id")
            if fpid and entry.get("financial_period_id"):
                return str(entry["financial_period_id"]) == str(fpid)
            spk = period.get("slot_period_key")
            if spk and entry.get("slot_period_key"):
                return str(entry["slot_period_key"]) == str(spk)
            fy, fp = str(period.get("fiscal_year") or ""), str(period.get("fiscal_period") or "")
            if entry.get("fiscal_year") is not None or entry.get("fiscal_period") is not None:
                return str(entry.get("fiscal_year") or "") == fy and str(entry.get("fiscal_period") or "") == fp
            if entry.get("effective_from") or entry.get("effective_to"):
                return covers(entry.get("effective_from"), entry.get("effective_to"), period)
            return False

        if isinstance(raw, list):
            if not period:
                return None
            for entry in raw:
                if isinstance(entry, dict) and _entry_matches(entry):
                    return dict(entry)
            return None
        if not isinstance(raw, dict):
            return None
        if raw.get("fiscal_year") is not None or raw.get("fiscal_period") is not None or raw.get("effective_from") or raw.get("effective_to"):
            return dict(raw) if _entry_matches(raw) else None
        if period and any(isinstance(v, dict) for v in raw.values()):
            fy, fp = str(period.get("fiscal_year") or ""), str(period.get("fiscal_period") or "")
            for candidate_key in (f"{fy}:{fp}", f"{fy}-{fp}", f"FY{fy}:{fp}"):
                if isinstance(raw.get(candidate_key), dict):
                    entry = raw[candidate_key]
                    if not basis_ref or not entry.get("basis_ref") or str(entry["basis_ref"]) == str(basis_ref):
                        return dict(entry)
            return None
        if basis_ref and raw.get("basis_ref") and str(raw["basis_ref"]) != str(basis_ref):
            return None
        return dict(raw)

    # --- mappings -------------------------------------------------------------------------------------------------
    def active_mappings(self, group_key: str, kpi_key: str) -> list[dict]:
        return [m for m in self.mappings if (m["group_key"], m["kpi_key"]) == (group_key, kpi_key)
                and m.get("state") in ("active", "test_active")]

    def mapping_applies(self, mapping: dict, period: dict) -> str | None:
        """None when the mapping may read this period (registry.mapping_applies, client side); otherwise why not. The
        backend checks again, against the record itself, before anything is published."""
        semantics = mapping.get("period_semantics") or "quarter"
        fiscal_period = period["fiscal_period"]
        if not (semantics == "quarter" and fiscal_period in ("Q1", "Q2", "Q3", "Q4")
                or semantics == "half" and fiscal_period in ("H1", "H2")
                or semantics == "nine_months" and fiscal_period == "9M" or semantics == "year" and fiscal_period == "FY"
                or semantics in ("instant", "ytd", "transition_stub", "custom_duration")):
            return f"a {semantics} mapping does not read {fiscal_period}"
        if not covers(mapping.get("effective_from"), mapping.get("effective_to"), period):
            return "outside the mapping's effective periods"
        if mapping.get("state") not in ("active", "test_active"):
            return f"the mapping is {mapping.get('state') or 'unrecorded'}, not active"
        linked = False
        for link in self.links_of(mapping["group_key"], mapping["kpi_key"], period):
            if link["metric_id"] != mapping["metric_id"]:
                return "the series is linked to another metric for this period"
            if link.get("definition_ref") and link["definition_ref"] != mapping["definition_ref"]:
                return "the series' definition for this period differs from the mapping's"
            if link.get("basis_ref") and link["basis_ref"] != mapping["basis_ref"]:
                return "the series' basis for this period differs from the mapping's"
            linked = linked or link["status"] == "established"
        if not linked:
            return "no established identity link of the series covers this period"
        for definition in self.definitions:
            if definition.get("metric_id") == mapping["metric_id"] and definition["definition_ref"] != mapping["definition_ref"] \
                    and definition.get("effective_from") and covers(definition.get("effective_from"), definition.get("effective_to"), period):
                return "another definition version of the metric covers this period"
        return None
