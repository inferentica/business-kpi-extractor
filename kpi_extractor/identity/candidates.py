"""Candidate generation: the union of signals that propose a predecessor for a line. A candidate is never a decision.

Signals (each recorded with what produced it): exact and folded labels, registry aliases, XBRL concepts and dimension
members, the reporting hierarchy (the same group), the business entity, active source mappings, a comparative disclosure
(the later document prints the earlier period under the line's name), an issuer reference naming both lines, and the
numbers of overlapping periods compared with source-aware rounding.

Numbers are a signal only: a large gap never removes a candidate another signal found, and agreement never decides.
There is no percentage threshold here or anywhere in identity resolution: two printed figures either agree within the
rounding their printing allows, or they do not."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from .passages import normalize

LABEL_EXACT, LABEL_FOLDED, LABEL_CONTAINS, ALIAS = "label_exact", "label_folded", "label_contains", "alias"
XBRL_CONCEPT, XBRL_MEMBER, HIERARCHY, ENTITY, MAPPING = "xbrl_concept", "xbrl_member", "hierarchy", "entity", "mapping"
COMPARATIVE, ISSUER_REFERENCE, NUMBERS_AGREE, NUMBERS_DIFFER = "comparative", "issuer_reference", "numbers_agree", "numbers_differ"

_STOP = frozenset({"and", "the", "of", "&", "revenue", "revenues", "net", "segment", "total", "sales", "group", "services"})


def fold(label: str) -> str:
    """A label compared without case, punctuation, a trailing measure word or spacing ("Rest of the world" and "Rest of
    World" differ by an article only and fold apart; "Supply Chain" and "Supply chain" fold together)."""
    text = normalize(label).lower()
    text = re.sub(r"[^\w&% ]+", " ", text)
    text = re.sub(r"\s+(?:revenues?|net revenues?|net sales|sales)$", "", text.strip())
    return " ".join(text.split())


def tokens(label: str) -> frozenset[str]:
    return frozenset(t for t in fold(label).split() if t not in _STOP)


def label_signals(old: str, new: str) -> list[str]:
    if normalize(old) == normalize(new):
        return [LABEL_EXACT]
    if fold(old) == fold(new):
        return [LABEL_FOLDED]
    a, b = tokens(old), tokens(new)
    return [LABEL_CONTAINS] if a and b and (a <= b or b <= a) else []


@dataclass(frozen=True)
class Printed:
    """A printed figure with its scale: what the printing allows it to mean."""
    text: str
    scale: Decimal

    @property
    def value(self) -> Decimal:
        text = self.text.replace(",", "").replace("$", "").replace("%", "").strip()
        negative = text.startswith("(") and text.endswith(")")
        number = Decimal(text.strip("()"))
        return (-number if negative else number) * self.scale

    @property
    def half_unit(self) -> Decimal:
        """Half the last printed digit, in base units: the rounding the printing allows."""
        digits = self.text.replace(",", "").strip("()$% ")
        places = len(digits.split(".")[1]) if "." in digits else 0
        return Decimal(1).scaleb(-places) * self.scale / 2


def agree_within_rounding(old: Printed, new: Printed) -> bool | None:
    """Whether two printings can be the same figure, given each one's printed precision; None when unreadable."""
    try:
        return abs(old.value - new.value) <= old.half_unit + new.half_unit
    except (InvalidOperation, ValueError, IndexError):
        return None


@dataclass
class Candidate:
    """A proposed predecessor (a series or a name) and every signal that proposed it."""
    subject: str
    signals: list[str] = field(default_factory=list)
    detail: dict = field(default_factory=dict)

    def add(self, signal: str, **detail) -> None:
        if signal not in self.signals:
            self.signals.append(signal)
        if detail:
            self.detail.setdefault(signal, []).append(detail)


def number_signals(candidate: Candidate, pairs: list[tuple[Printed, Printed, str]]) -> None:
    """Adds the numbers' signal for each overlapping period: agreement or a difference, never a removal."""
    for old, new, period in pairs:
        agrees = agree_within_rounding(old, new)
        if agrees is True:
            candidate.add(NUMBERS_AGREE, period=period)
        elif agrees is False:
            candidate.add(NUMBERS_DIFFER, period=period, old=str(old.value), new=str(new.value))


def registry_candidates(view, label: str, group_key: str | None = None, xbrl: dict | None = None) -> list[Candidate]:
    """Every registry series a reading's label, XBRL identity or group proposes (a RegistryView); none is decided."""
    found: dict[str, Candidate] = {}

    def series_candidate(group: str, kpi: str) -> Candidate:
        return found.setdefault(f"{group}.{kpi}", Candidate(f"{group}.{kpi}"))

    for name in view.find_by_name(label):
        for group, kpi in view.series_of_metric(name["subject_id"]):
            series_candidate(group, kpi).add(ALIAS, name=name["name"])
    for link in view.links:
        candidate = None
        metric = view.metric(link["metric_id"]) or {}
        for name in view.aliases(link["metric_id"]):
            if (signals := label_signals(name, label)):
                candidate = series_candidate(link["group_key"], link["kpi_key"])
                for signal in signals:
                    candidate.add(signal, name=name)
        if group_key and link["group_key"] == group_key:
            series_candidate(link["group_key"], link["kpi_key"]).add(HIERARCHY, group_key=group_key)
        if metric.get("entity_id") and candidate is not None:
            candidate.add(ENTITY, entity_id=metric["entity_id"])
    for mapping in view.mappings:
        if mapping.get("state") not in ("active", "test_active"):
            continue
        locator = mapping.get("locator") or {}
        if xbrl and mapping.get("source_kind") == "xbrl" and locator.get("concept") == xbrl.get("concept"):
            candidate = series_candidate(mapping["group_key"], mapping["kpi_key"])
            candidate.add(XBRL_CONCEPT, concept=xbrl["concept"])
            members = set((xbrl.get("dimensions") or {}).values())
            if members & set((locator.get("dimensions") or {}).values()):
                candidate.add(XBRL_MEMBER, members=sorted(members))
            candidate.add(MAPPING, mapping_id=mapping["mapping_id"])
        elif mapping.get("source_kind") in ("table", "text") and locator.get("row_label") \
                and label_signals(locator["row_label"], label):
            series_candidate(mapping["group_key"], mapping["kpi_key"]).add(MAPPING, mapping_id=mapping["mapping_id"])
    return list(found.values())
