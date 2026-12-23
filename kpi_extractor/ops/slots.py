"""What the publication log serves for the run's companies (the control plane's read-only `l5_slots` operation), and the
decisions the extractor takes from it: which basis and definition a figure belongs to, the slot's head event, and
whether a reading is a first publication, another disclosure of what is served, or a different figure left for review.

References (owner ruling, 2026-12-05): a period with a recorded default basis takes it; otherwise a series the log
already holds (any slot of it, withdrawn ones too) continues the basis_ref and definition_ref its latest period uses,
`legacy:unknown` included. Only a series with no observation in the log gets new ones, named as contracts 3.2 and the
backend's tests name them: `def:<company_id>:<group_key>:<kpi_key>:1` and `basis:<company_id>:<group_key>:1`.
The extractor never corrects a served figure on its own: a different value at a served slot is logged and left.

Continuity (contract v2 section 8.2): equal value, unit and currency never make two printings one observation. A reading
joins an observation already served only on a basis the extractor can state truthfully: `xbrl_fact` (an XBRL record of
the complete context of the observation's own reproducible XBRL evidence: the same concept, dimensions and exact period,
instant or start and end, a period that is the observation's fiscal period) or `mapping` (the owner `mapping_ref` its
reproducible evidence already cites, naming its own series). `relationship` is never stated: the extractor does not know a
relationship's source scope. A new period of a series the log already holds is published only with the active owner
spec's `mapping_ref` for the series, XBRL evidence of the series' concept and dimensions over a period that fits the
observation's, or a period-rule derivation; a new series needs none. Anything else is held (`continuity_unestablished`,
`attachment_unestablished`), never published: Phase 3 resolves identity. `legacy:unknown` stays unknown: a legacy-only
series has no native evidence, so only an owner mapping continues it.

Read from `l5_slots`: per slot `role`, `xbrl_identity` (`{concept, dimensions, period}` of its reproducible XBRL
evidence, or null; without `period` nothing is attached by `xbrl_fact`) and `mapping_refs`; and `owner_mappings`
(`[{company_id, line, mapping_ref}]`: the backend's fingerprints of the active owner spec's lines,
`sources:spec<version>:<group>.<kpi>@<16 hex>`), the only mapping_ref an owner record ever states. Supporting
observations are no served series and need no continuation.

Registry continuation (Phase 3, §14.4; only when the book is given the run's `RegistryView`s): a new period of an
existing series, legacy ones included, may continue on a registry decision instead of an owner mapping, and never on its
stored keys alone. The series' live link for the period must be `established` (an unresolved legacy identity, an
UNCERTAIN relationship or a provisional link holds), its definition and basis must be the reading's (a changed
definition or basis holds), no entity-level change may cover the period (cross-measure), and then either an active
registry source mapping applies to the period (`RegistryView.mapping_applies`) and the reading's own reproducible record
is that mapping's place (its XBRL concept and dimensions, table row or text anchor), or a live decided SAME or RENAMED
relationship of the series covers the period and its quotations cite the reading's document (`evidence_documents`). The
decision carries its `continuity` (`{"kind": "mapping" | "relationship", "ref"}`); nothing pretends to be an owner mapping.
An earlier disclosure of a served observation joins it with `relationship` continuity only under such a relationship
whose quotations cite that earlier document; a different figure is held as before.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from ..domain.derivation import exact
from ..domain.periods import inclusive_days, parse_fiscal_year_parts
from ..registry.view import CONTINUOUS, SEPARATE, RegistryView, covers, period_rank


def definition_ref_for(company_id: str, group_key: str, kpi_key: str) -> str:
    return f"def:{company_id}:{group_key}:{kpi_key}:1"


def basis_ref_for(company_id: str, group_key: str) -> str:
    return f"basis:{company_id}:{group_key}:1"


_MAPPING = re.compile(r"^sources:(?:v|spec)[0-9]+:(?P<line>[^@]+)@")


def names_series(mapping_ref: str | None, row: dict) -> bool:
    """Whether an owner mapping reference (`sources:spec<version>:<group>.<kpi>@<16 hex>`, as `l5_slots`'
    `owner_mappings` gives it) names the row's own series."""
    match = _MAPPING.match(mapping_ref or "")
    return match is not None and match["line"] == f"{row['group_key']}.{row['kpi_key']}"


PERIOD_RULES = ("q4_from_fy_less_q1_q3", "q4_from_fy_less_9m", "h2_from_fy_less_h1", "fy_from_quarters")


# The days a duration fact spans for each fiscal period it can be (contract v2 section 8.2, XBRL context).
SPANS = {"Q1": (80, 100), "Q2": (80, 100), "Q3": (80, 100), "Q4": (80, 100), "H1": (170, 200), "H2": (170, 200),
         "9M": (260, 290), "FY": (350, 380)}


def _period_key(period) -> str | None:
    """An XBRL period ({"instant"} or {"start", "end"}) as canonical JSON, or None when it is neither."""
    if not isinstance(period, dict):
        return None
    if period.get("instant"):
        return json.dumps({"instant": str(period["instant"])[:10]})
    if period.get("start") and period.get("end"):
        return json.dumps({"start": str(period["start"])[:10], "end": str(period["end"])[:10]}, sort_keys=True)
    return None


def period_fits(period: dict | None, row: dict) -> bool:
    """Whether an XBRL period is the observation's: an instant on its period end, or a duration ending on it whose
    inclusive days fit its fiscal period (quarter 80-100, half 170-200, nine months 260-290, year 350-380), matching
    PostgreSQL `xbrl_period_fits` (`end - start + 1`)."""
    end = str(row.get("period_end"))[:10]
    if not isinstance(period, dict):
        return False
    if period.get("instant"):
        return str(period["instant"])[:10] == end
    if not (period.get("start") and period.get("end")) or str(period["end"])[:10] != end:
        return False
    row_start = row.get("period_start_date")
    if row_start and str(period["start"])[:10] == str(row_start)[:10]:
        return True
    low, high = SPANS.get(row.get("fiscal_period"), (0, -1))
    days = inclusive_days(date.fromisoformat(str(period["start"])[:10]), date.fromisoformat(str(period["end"])[:10]))
    return low <= days <= high


def _identity(evidence) -> tuple[str, str] | None:
    """(concept, dimensions as canonical JSON) of a reproducible XBRL record, or None."""
    payload = evidence.payload()
    if payload.get("kind") != "xbrl" or payload.get("completeness") != "reproducible":
        return None
    locator = payload.get("locator") or {}
    return (locator["concept"], json.dumps(locator.get("dimensions") or {}, sort_keys=True)) if locator.get("concept") else None


def _record_period(evidence) -> dict | None:
    return (evidence.payload().get("locator") or {}).get("period")


def _held_identity(slot: dict) -> tuple[str, str] | None:
    """The slot's `xbrl_identity` as (concept, dimensions JSON), or None."""
    identity = slot.get("xbrl_identity")
    if not isinstance(identity, dict) or not identity.get("concept"):
        return None
    return identity["concept"], json.dumps(identity.get("dimensions") or {}, sort_keys=True)


def _held_period(slot: dict) -> str | None:
    """The period of the slot's existing XBRL evidence (`xbrl_identity.period`), or None while l5_slots gives none."""
    identity = slot.get("xbrl_identity")
    return _period_key(identity.get("period")) if isinstance(identity, dict) else None


def _period_rule(evidence) -> bool:
    payload = evidence.payload()
    return payload.get("kind") == "derivation" and payload.get("completeness") == "reproducible" \
        and (payload.get("locator") or {}).get("rule") in PERIOD_RULES


@dataclass(frozen=True)
class Decision:
    action: str                       # "publish" | "add" | "hold"
    basis_ref: str | None = None
    definition_ref: str | None = None
    predecessor_event_id: str | None = None
    reason_code: str = "first_disclosure"
    related_event_ids: tuple[str, ...] = ()
    observation_id: str | None = None  # "add": the served observation the evidence joins
    why: str = ""
    reason: str = ""                  # "hold": continuity_unestablished | attachment_unestablished | served_figure_differs
    added: tuple = ()                 # "add": ((evidence, continuity), ...) for the records whose continuity is stated
    continuity: dict | None = None    # "publish": the registry decision a new period continues on ({"kind", "ref"})


_RANK = {"Q1": 1, "H1": 2, "Q2": 2, "Q3": 3, "Q4": 4, "H2": 4, "FY": 5}


def _slot_period_key_of(item: dict) -> str:
    return str(item.get("slot_period_key") or item.get("financial_period_id") or f"{item['fiscal_year']}:{item['fiscal_period']}")


def _slot_key(company: str, group: str, kpi: str, slot_period_key: str, basis: str) -> tuple:
    return company, group, kpi, str(slot_period_key), basis


class SlotBook:
    """The `l5_slots` answer, kept for the run and moved forward by each committed batch (`record`)."""

    def __init__(self, answer: dict | None, company_id: str | None = None,
                 registry: dict[str, RegistryView] | None = None):
        answer = (answer or {}).get("result", answer or {})
        self.registry = dict(registry or {})
        self.slots: dict[tuple, dict] = {}
        self._slots_by_fy_fp: dict[tuple, list[dict]] = {}
        for slot in answer.get("slots") or []:
            self._index_slot(dict(slot))
        self.defaults: dict[tuple, str] = {}
        for d in answer.get("basis_defaults") or []:
            self.defaults[(d["company_id"], d["group_key"], _slot_period_key_of(d))] = d["basis_ref"]
        # The active owner spec's line fingerprints, computed by the backend: the only mapping_ref an owner record states.
        self.owner_mappings = {(m["company_id"], m["line"]): m["mapping_ref"] for m in answer.get("owner_mappings") or []}
        known = {key[0] for key in self.slots} | {key[0] for key in self.defaults}
        self.company_id = company_id or answer.get("company_id") or (next(iter(known)) if len(known) == 1 else None)

    def _index_slot(self, stored: dict) -> None:
        pkey = _slot_period_key_of(stored)
        stored.setdefault("slot_period_key", pkey)
        self.slots[_slot_key(stored["company_id"], stored["group_key"], stored["kpi_key"], pkey, stored["basis_ref"])] = stored
        fy_fp_key = (stored["company_id"], stored["group_key"], stored["kpi_key"],
                     str(stored["fiscal_year"]), stored["fiscal_period"], stored["basis_ref"])
        bucket = self._slots_by_fy_fp.setdefault(fy_fp_key, [])
        bucket[:] = [s for s in bucket if _slot_period_key_of(s) != pkey]
        bucket.append(stored)

    def mappings_of(self, company: str | None) -> dict[str, str]:
        """{line: mapping_ref} of the company's active owner spec, as `l5_slots`' `owner_mappings` gives them."""
        return {line: ref for (owner, line), ref in self.owner_mappings.items() if owner == company}

    @classmethod
    def load(cls, control, company_id: str | None = None, registry: dict[str, RegistryView] | None = None) -> "SlotBook":
        return cls(control.call("l5_slots"), company_id, registry)

    # --- references -------------------------------------------------------------------------------------------------

    def _series(self, company: str, row: dict) -> list[dict]:
        """The series' slots, latest period last (non-truncating fiscal year ordering)."""
        slots = [slot for key, slot in self.slots.items() if key[:3] == (company, row["group_key"], row["kpi_key"])]
        def _key(slot: dict) -> tuple[int, str, int]:
            year_num, suffix = parse_fiscal_year_parts(slot.get("fiscal_year"))
            return (year_num or 0, suffix, _RANK.get(slot.get("fiscal_period") or "", 0))
        return sorted(slots, key=_key)

    def basis_of(self, company: str, row: dict) -> str:
        year, period = str(row["fiscal_year"]), row["fiscal_period"]
        pkey = _slot_period_key_of(row)
        if basis := self.defaults.get((company, row["group_key"], pkey)):
            return basis
        if pkey != f"{year}:{period}":
            if basis := self.defaults.get((company, row["group_key"], f"{year}:{period}")):
                return basis
        served = [key[4] for key in self.slots if key[:4] == (company, row["group_key"], row["kpi_key"], pkey)]
        if not served and not (row.get("slot_period_key") or row.get("financial_period_id")):
            served = [
                slot["basis_ref"] for key, bucket in self._slots_by_fy_fp.items()
                if key[:5] == (company, row["group_key"], row["kpi_key"], year, period)
                for slot in bucket
            ]
        if len(set(served)) == 1:
            return served[0]
        series = self._series(company, row)
        return series[-1]["basis_ref"] if series else basis_ref_for(company, row["group_key"])

    def definition_of(self, company: str, row: dict, basis: str) -> str:
        head = self.head(company, row, basis)
        if head and head.get("definition_ref"):
            return head["definition_ref"]
        series = [slot for slot in self._series(company, row) if slot.get("definition_ref")]
        return series[-1]["definition_ref"] if series else definition_ref_for(company, row["group_key"], row["kpi_key"])

    def head(self, company: str, row: dict, basis: str) -> dict | None:
        explicit_pkey = row.get("slot_period_key") or row.get("financial_period_id")
        if explicit_pkey:
            return self.slots.get(_slot_key(company, row["group_key"], row["kpi_key"], str(explicit_pkey), basis))
        legacy_pkey = f"{row['fiscal_year']}:{row['fiscal_period']}"
        if found := self.slots.get(_slot_key(company, row["group_key"], row["kpi_key"], legacy_pkey, basis)):
            return found
        matches = self._slots_by_fy_fp.get(
            (company, row["group_key"], row["kpi_key"], str(row["fiscal_year"]), row["fiscal_period"], basis), []
        )
        return matches[0] if len(matches) == 1 else None

    def series_xbrl(self, company: str, row: dict) -> set[tuple[str, str]]:
        """The (concept, dimensions) of the series' earlier native reproducible XBRL evidence (`xbrl_identity`)."""
        return {identity for slot in self._series(company, row) if (identity := _held_identity(slot)) is not None}

    # --- decisions --------------------------------------------------------------------------------------------------

    def continues(self, company: str, row: dict, evidence=()) -> str | None:
        """None when the reading may publish a new period of its series (a new series, an owner mapping naming the series,
        or XBRL evidence of the series' concept and dimensions); otherwise why not (contract v2 section 8.2)."""
        series = [slot for slot in self._series(company, row) if slot.get("role") != "supporting"]
        if not series:
            return None
        known = self.series_xbrl(company, row)
        mapped = self.owner_mappings.get((company, f"{row['group_key']}.{row['kpi_key']}"))
        for item in evidence:
            if (item.mapping_ref and item.mapping_ref == mapped and names_series(item.mapping_ref, row)) \
                    or (_identity(item) is not None and _identity(item) in known and period_fits(_record_period(item), row)) \
                    or _period_rule(item):
                return None
        legacy = all(slot.get("basis_ref") == "legacy:unknown" for slot in series)
        return (f"{'a legacy-only' if legacy else 'the'} series already has observations and the reading names no owner "
                f"mapping of the series" + ("" if legacy else " nor its XBRL concept and dimensions"))

    def attach(self, head: dict, row: dict, evidence=()) -> tuple[tuple, str]:
        """((evidence, continuity), ...) for each record that may join the served observation, and why none may."""
        if "xbrl_identity" not in head and "mapping_refs" not in head:
            return (), "l5_slots names no identity of the served observation, so no continuity can be stated"
        held, held_period, mapped = _held_identity(head), _held_period(head), set(head.get("mapping_refs") or ())
        added = []
        for item in evidence:
            # The complete XBRL context: concept, dimensions and the exact period of the served observation's own XBRL
            # evidence (a slot answer without that period attaches nothing), a period that is the observation's.
            if held is not None and held_period is not None and _identity(item) == held \
                    and _period_key(_record_period(item)) == held_period and period_fits(_record_period(item), row):
                added.append((item, {"basis": "xbrl_fact"}))
            elif item.mapping_ref and item.mapping_ref in mapped and names_series(item.mapping_ref, row):
                added.append((item, {"basis": "mapping"}))
            elif (relationship := self._covering_relationship(head.get("company_id") or self.company_id, row, item)) is not None:
                added.append((item, {"basis": "relationship", "ref": relationship}))
        return tuple(added), ("" if added else "no record is the served observation's XBRL fact or owner mapping, nor a "
                                               "document a SAME relationship of the series cites: equal numbers never "
                                               "make two printings one observation")

    def decide(self, company: str, row: dict, evidence=()) -> Decision:
        basis = self.basis_of(company, row)
        definition = self.definition_of(company, row, basis)
        head = self.head(company, row, basis)
        if head is not None and head.get("head_type") != "WITHDRAW" and head.get("observation_id") is not None:
            if not same_figure(head, row):
                return Decision("hold", basis, definition, reason="served_figure_differs",
                                why=f"the slot serves {head.get('value')} {head.get('unit')}, the reading gives "
                                    f"{row['value']}: a different figure is left for review")
            added, why = self.attach(head, row, evidence)
            if not added:
                return Decision("hold", basis, definition, reason="attachment_unestablished", why=why)
            return Decision("add", basis, definition, observation_id=head["observation_id"], added=added)
        continuity = None
        if why := self.continues(company, row, evidence):
            continuity, registry_why = self.registry_continuity(company, row, basis, definition, evidence)
            if continuity is None:
                return Decision("hold", basis, definition, reason="continuity_unestablished",
                                why=why + (f"; registry: {registry_why}" if registry_why else ""))
        if head is None:
            return Decision("publish", basis, definition, continuity=continuity)
        return Decision("publish", basis, definition, head["head_event_id"], "republish", (head["head_event_id"],),
                        continuity=continuity)

    # --- registry continuation (Phase 3) ----------------------------------------------------------------------------

    def _covering_relationship(self, company: str | None, row: dict, item) -> str | None:
        """A live decided SAME or RENAMED relationship of the row's series covering its period whose quotations cite the
        record's document (and the record is reproducible), or None."""
        view = self.registry.get(company) if company else None
        payload = item.payload()
        if view is None or payload.get("completeness") != "reproducible" or not payload.get("document_ref"):
            return None
        period = {"fiscal_year": str(row["fiscal_year"]), "fiscal_period": row["fiscal_period"]}
        for relationship in view.relationships_of(row["group_key"], row["kpi_key"]):
            if relationship["type"] in CONTINUOUS and relationship.get("decided_by") not in (None, "legacy") \
                    and covers(relationship.get("effective_from"), relationship.get("effective_to"), period) \
                    and payload["document_ref"] in view.relationship_documents(relationship):
                return relationship["relationship_id"]
        return None

    def registry_continuity(self, company: str, row: dict, basis: str, definition: str, evidence=()) -> tuple[dict | None, str]:
        """({"kind", "ref"}, "") when a registry decision continues the series for this reading; otherwise (None, why)."""
        view = self.registry.get(company)
        if view is None:
            return None, ""
        from ..identity.resolver import cross_measure_hold    # identity reads the registry; slots only asks it
        series, period = (row["group_key"], row["kpi_key"]), {"fiscal_year": str(row["fiscal_year"]),
                                                             "fiscal_period": row["fiscal_period"]}
        if held := cross_measure_hold(view, series, period):
            return None, held
        certainty = view.certainty(*series, period)
        if certainty != "resolved":
            return None, f"the series' registry identity is {certainty} (unresolved identity)"
        links = [l for l in view.links_of(*series, period) if l["status"] == "established"]
        if not links:
            return None, "no established registry link of the series covers this period (unresolved identity)"
        link = links[0]
        if link.get("definition_ref") and link["definition_ref"] != definition:
            return None, f"changed definition: the series is linked under {link['definition_ref']}, the reading is {definition}"
        if link.get("basis_ref") and link["basis_ref"] != basis:
            return None, f"changed basis: the series is linked under {link['basis_ref']}, the reading is on {basis}"
        if why := self._registry_change(view, company, row, series, period, basis, definition, link["metric_id"]):
            return None, why
        tried = []
        for mapping in view.active_mappings(*series):
            why = view.mapping_applies(mapping, period)
            if why is None and any(_at_mapping(item, mapping, row) for item in evidence):
                return {"kind": "mapping", "ref": mapping["mapping_id"]}, ""
            tried.append(f"{mapping['mapping_id'][:12]}: {why or 'the reading is not at its place'}")
        for item in evidence:
            if (relationship := self._covering_relationship(company, row, item)) is not None:
                return {"kind": "relationship", "ref": relationship}, ""
        return None, ("the series' registry identity is established, but no active mapping applies to this reading's "
                      "place and no SAME or RENAMED relationship's quotations cite its document"
                      + (f" (mappings: {'; '.join(tried)})" if tried else " (no active mapping)"))

    def cite_mapping(self, company: str, row: dict, evidence, continuity: dict | None) -> tuple:
        """The evidence with each record read at the continuing registry mapping's place citing it (`mapping_ref`): the
        backend checks the record against the exact mapping it names (evidence contract §8.2, Phase 3). Unchanged for any
        other continuity, and records elsewhere keep their own references."""
        evidence = tuple(evidence)
        if not continuity or continuity.get("kind") != "mapping":
            return evidence
        view = self.registry.get(company)
        mapping = next((m for m in (view.mappings if view else ()) if m["mapping_id"] == continuity.get("ref")), None)
        if mapping is None:
            return evidence
        return tuple(replace(item, mapping_ref=mapping["mapping_id"]) if item.mapping_ref is None and _at_mapping(item, mapping, row)
                     else item for item in evidence)

    def _registry_change(self, view: RegistryView, company: str, row: dict, series, period, basis, definition,
                         metric_id) -> str:
        """A recorded change between the series' latest served period and this one: another definition version of the
        metric or another basis of the group covering the period, or a separating relationship of the series."""
        for version in view.definitions:
            if version.get("metric_id") == metric_id and version["definition_ref"] != definition \
                    and version.get("effective_from") and covers(version.get("effective_from"), version.get("effective_to"), period):
                return f"changed definition: {version['definition_ref']} covers this period"
        for other in view.bases:
            if other.get("group_key") == row["group_key"] and other["basis_ref"] != basis and other.get("effective_from") \
                    and covers(other.get("effective_from"), other.get("effective_to"), period):
                return f"changed basis: {other['basis_ref']} covers this period"
        served = [slot for slot in self._series(company, row) if slot.get("role") != "supporting"]
        latest = period_rank({"fiscal_year": str(served[-1]["fiscal_year"]), "fiscal_period": served[-1]["fiscal_period"]}) \
            if served else None
        target_rank = period_rank(period)
        for relationship in view.relationships_of(*series):
            start = period_rank(relationship.get("effective_from"))
            if relationship["type"] in SEPARATE - {"NEW"} and start is not None and target_rank is not None \
                    and start <= target_rank and (latest is None or start > latest):
                return f"the registry records a {relationship['type']} of the series from {relationship['effective_from']}"
        return ""

    def record(self, request: dict, answer: dict | None, available: dict[str, tuple[str, str, str, str | None]]) -> None:
        """A committed batch's new heads: each event's observation now heads its slot. `available` gives, per observation
        ref, (availability, precision, confidence, zone) from its evidence."""
        result = (answer or {}).get("result", answer or {})
        refs = result.get("observations") or {}
        by_id = {refs.get(o["ref"]): o for o in request.get("observations") or [] if refs.get(o["ref"])}
        for event in result.get("events") or []:
            observation = by_id.get(event.get("observation_id"))
            if observation is None or event.get("type") == "WITHDRAW":
                continue
            at = available.get(observation["ref"], (None, "unknown", "unknown", None))
            proven = [e for e in observation.get("evidence") or [] if e.get("completeness") == "reproducible"]
            xbrl = next(({"concept": e["locator"]["concept"], "dimensions": e["locator"].get("dimensions") or {},
                          "period": e["locator"].get("period")} for e in proven if e["kind"] == "xbrl"), None)
            mapped = sorted({e["mapping_ref"] for e in proven if e.get("mapping_ref")})
            slot_entry = {
                **{name: observation[name] for name in ("company_id", "group_key", "kpi_key", "fiscal_year",
                                                        "fiscal_period", "basis_ref", "unit", "currency", "definition_ref",
                                                        "value")},
                **{name: observation[name] for name in ("financial_period_id", "unit_descriptor")
                   if observation.get(name) is not None},
                "slot_period_key": str(event.get("slot_period_key") or observation.get("financial_period_id")
                                       or f"{observation['fiscal_year']}:{observation['fiscal_period']}"),
                "head_event_id": event["event_id"], "head_type": event.get("type"),
                "observation_id": event["observation_id"], "available_at": at[0], "available_precision": at[1],
                "available_confidence": at[2], "available_zone": at[3], "role": observation.get("role"), "xbrl_identity": xbrl, "mapping_refs": mapped,
            }
            self._index_slot(slot_entry)


def _at_mapping(evidence, mapping: dict, row: dict) -> bool:
    """Whether a reproducible record was read at the registry mapping's place: its XBRL concept and dimensions over a
    period that fits the observation, its table row label, or its text anchor phrase. A caller's metric ID is no proof."""
    payload = evidence.payload()
    if payload.get("completeness") != "reproducible":
        return False
    locator, place = payload.get("locator") or {}, mapping.get("locator") or {}
    kind = mapping.get("source_kind")
    if kind == "xbrl" and payload.get("kind") == "xbrl":
        return locator.get("concept") == place.get("concept") \
            and (locator.get("dimensions") or {}) == (place.get("dimensions") or {}) and period_fits(locator.get("period"), row)
    # Case and spacing aside, and a trailing footnote marker ("Everyone Everywhere(a)") dropped, as the owner reader
    # matches a row and the backend checks it.
    squash = lambda text: re.sub(r"(?:\s*(?:\([0-9a-z]\)|\*+))+\s*$", "", re.sub(r"\s+", " ", str(text or "")).strip()).casefold()   # noqa: E731
    if kind == "table" and payload.get("kind") == "table":
        # The row, and the table the mapping was proven in, as the backend checks them: its literal heading when it has
        # one (in the record's heading or section path), else the row that opens its block (the owner source's
        # `section`) in the record's section path, else a literal anchor there; none of these: not checkable.
        sections = [squash(part) for part in locator.get("section") or []]
        where = squash(" ".join([str(locator.get("heading") or "")] + [str(part) for part in locator.get("section") or []]))
        if not place.get("row_label") or squash(locator.get("row_label")) != squash(place.get("row_label")):
            return False
        if place.get("heading"):
            return squash(place["heading"]) in where
        if isinstance(place.get("section"), str) and place["section"]:
            return squash(place["section"]) in sections
        for key in ("section", "section_path"):
            if isinstance(place.get(key), list) and place[key]:
                return all(squash(part) in sections for part in place[key])
        return bool(place.get("anchor")) and squash(place["anchor"]) in where
    if kind == "text" and payload.get("kind") == "text":
        return bool(place.get("anchor")) and squash(place.get("anchor")) in squash(locator.get("quote"))
    return False


def same_figure(slot: dict, row: dict) -> bool:
    """The served observation is this reading's figure: the same exact value, unit and currency."""
    try:
        return exact(Decimal(str(slot["value"]))) == exact(row["value"]) and slot.get("unit") == row.get("unit") \
            and (slot.get("currency") or None) == (row.get("currency") or None)
    except (ArithmeticError, TypeError, ValueError, KeyError):
        return False
