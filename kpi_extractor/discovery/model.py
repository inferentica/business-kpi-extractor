"""What discovery knows and what it finds.

`Known` is the company's established structure as the refresh reads it: each known line's XBRL source (concepts, the
exact members, wrapper members to ignore), its printed label and, where the line was read from a table, the table's
section and caption. It comes from an owner spec's `sources` (`Known.from_sources`) or from the registry's mappings
(`Known.from_registry`); discovery reads it and never changes it.

`Discovery` is one candidate: a kind the backend knows (`registry.candidates.kind`), a signature that names the thing
found and never its period or value (so a repeated disclosure, or two runs finding it at once, is one candidate:
`candidate_id_of` is the backend's `registry.candidate_id_of`), and its readings, each with the evidence a reader built.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

KINDS = ("new_member", "new_group", "new_table_metric", "new_text_metric", "reporting_change", "historical_period", "identity")
_FOOTNOTE = re.compile(r"\s*(?:\([a-z0-9]\)|\*+)\s*$")


def normalized(label: str) -> str:
    """A printed label as discovery compares it within one company: footnote marks, punctuation and case dropped."""
    text = _FOOTNOTE.sub("", (label or "").strip())
    text = text.replace("&", " and ")
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


def slug(label: str) -> str:
    return "_".join(normalized(label).split())[:60] or "line"


# --- the backend's content address ------------------------------------------------------------------------------------

def jsonb_text(value) -> str:
    """`value::text` as PostgreSQL prints a jsonb value: object keys ordered by length and then bytes, `", "` and `": "`
    separators, strings JSON-escaped without escaping non-ASCII."""
    if isinstance(value, dict):
        keys = sorted(value, key=lambda key: (len(key.encode("utf-8")), key.encode("utf-8")))
        return "{" + ", ".join(f"{json.dumps(key, ensure_ascii=False)}: {jsonb_text(value[key])}" for key in keys) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(jsonb_text(item) for item in value) + "]"
    if isinstance(value, bool) or value is None:
        return json.dumps(value)
    if isinstance(value, (int, str)):
        return json.dumps(value, ensure_ascii=False)
    raise TypeError(f"a candidate signature holds text, integers, booleans, lists and objects, not {type(value).__name__}")


def candidate_id_of(company_id: str, kind: str, signature: dict) -> str:
    """registry.candidate_id_of: `cand_` + the first 32 hex of SHA-256 of `company|kind|signature::text`."""
    text = f"{company_id}|{kind}|{jsonb_text(signature)}"
    return "cand_" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


# --- what a discovery is: the context its keys and definition are made of (§5.2) ------------------------------------

# Signature parts that place a line (the entity it is a line of) and those that state what is measured.
_ENTITY_PARTS = ("members", "group", "section", "scope", "metric")
_MEASURE_PARTS = ("concept", "total", "measure")


def _digest(value: dict) -> str:
    return hashlib.sha256(jsonb_text(value).encode("utf-8")).hexdigest()[:8]


def entity_context(discovery: "Discovery") -> dict:
    """What identifies the entity a discovery is a line of: its kind and printed name with its dimensional context (an
    XBRL member set) or its source section (a table's group, section path and scope words; a sentence's metric). The
    same name in another context is another entity until a decision says otherwise."""
    signature = discovery.signature
    return {"kind": discovery.entity_kind or "business", "label": normalized(discovery.label),
            **{part: signature[part] for part in _ENTITY_PARTS if part in signature}}


def metric_context(discovery: "Discovery") -> dict:
    """The entity's context with what is measured and on which basis: the measure and its unit, the XBRL concept, the
    block's total row (its economic scope) and the structure it is printed on."""
    signature = discovery.signature
    out = {**entity_context(discovery), "measure": discovery.measure or "", "unit": unit_of(discovery.measure),
           **{part: signature[part] for part in _MEASURE_PARTS if part in signature}}
    if discovery.detail.get("structure"):
        out["structure"] = discovery.detail["structure"]
    return out


def unit_of(measure: str | None) -> str:
    return "count" if measure == "operating_statistic" else "currency"


def entity_key_of(discovery: "Discovery") -> str:
    """`<kind>:<name slug>~<8 hex of entity_context>`: readable, and distinct wherever the context differs."""
    return f"{discovery.entity_kind or 'business'}:{slug(discovery.label)}~{_digest(entity_context(discovery))}"


def metric_key_of(discovery: "Discovery", series: tuple[str, str]) -> str:
    """`<group>.<kpi>~<8 hex of metric_context>`: the series it is established on, and its context."""
    return f"{series[0]}.{series[1]}~{_digest(metric_context(discovery))}"


def context_digest(discovery: "Discovery") -> str:
    return _digest(metric_context(discovery))


def scope_suffix(discovery: "Discovery") -> str:
    """The scope and basis words that set a discovery apart, as a key suffix ("discontinued", "external"); "" for none."""
    from .equivalence import scope_words
    words = discovery.signature.get("scope") or scope_words(str(discovery.signature.get("section") or ""),
                                                            str(discovery.detail.get("section") or ""))
    return "_".join(words)


def definition_terms(discovery: "Discovery") -> dict:
    """The terms of the definition a discovery is established under: what a later disclosure must still state for the
    candidate to continue its metric (`establish.definition_change`)."""
    context = metric_context(discovery)
    terms = {"measure": discovery.measure, "entity": discovery.label, "source": discovery.signature.get("source")}
    terms.update({k: v for k, v in context.items() if k not in ("kind", "label", "measure")})
    return terms


# --- the known structure ----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class KnownLine:
    group_key: str
    kpi_key: str
    concepts: tuple[str, ...] = ()
    members: tuple[tuple[str, str], ...] = ()          # (axis, member) local names, wrappers dropped
    ignore: tuple[str, ...] = ()
    label: str = ""                                    # the label the line was last printed or tagged with
    section: str = ""                                  # the table section the line was read under ("Direct Revenue:")
    caption: str = ""                                  # words of the table's caption, as a regular expression
    metric_id: str | None = None
    retired: bool = False                              # ended or relabeled: its member is never continued or re-found

    @property
    def member_map(self) -> dict[str, str]:
        return dict(self.members)

    @property
    def labels(self) -> list[str]:
        """Its labels: one, or aliases joined by " | " (the table's row label and the member's tagged label)."""
        return [name.strip() for name in self.label.split(" | ") if name.strip()]


@dataclass
class Known:
    lines: list[KnownLine] = field(default_factory=list)

    @classmethod
    def from_sources(cls, lines: dict, labels: dict[str, str] | None = None, tables: dict[str, dict] | None = None) -> "Known":
        """From an owner spec's `sources.lines` ({"group.kpi": {"report": {...}, "release": {...}}}), with the lines' labels
        and, per group, the section and caption its table was read under."""
        labels, tables, out = labels or {}, tables or {}, []
        for key, mapping in sorted(lines.items()):
            group, kpi = key.split(".", 1)
            report = (mapping or {}).get("report") or {}
            xbrl = report.get("kind") == "xbrl"
            where = tables.get(group) or {}
            out.append(KnownLine(group, kpi, tuple(report.get("concepts") or ()) if xbrl else (),
                                 tuple(sorted((report.get("members") or {}).items())) if xbrl else (),
                                 tuple(report.get("ignore") or ()) if xbrl else (), labels.get(key, ""),
                                 where.get("section", ""), where.get("caption", "")))
        return cls(out)

    @classmethod
    def from_registry(cls, view) -> "Known":
        """From a RegistryView: each live mapping's XBRL locator ({concepts, members, ignore}) and its series' metric; the
        names the registry holds for the metric give its labels. Table and text mappings give the label only."""
        out = []
        for mapping in view.mappings:
            if mapping.get("state") in ("retired", "incompatible"):
                continue
            locator = mapping.get("locator") or {}
            xbrl = mapping.get("source_kind") == "xbrl"
            names = view.aliases(mapping["metric_id"]) if mapping.get("metric_id") else []
            out.append(KnownLine(mapping["group_key"], mapping["kpi_key"],
                                 tuple(locator.get("concepts") or ([locator["concept"]] if locator.get("concept") else []))
                                 if xbrl else (),
                                 tuple(sorted((locator.get("members") or {}).items())) if xbrl else (),
                                 tuple(locator.get("ignore") or ()) if xbrl else (),
                                 locator.get("row") or (names[0] if names else ""), locator.get("section") or "",
                                 locator.get("anchor") or "", mapping.get("metric_id")))
        return cls(out)

    def groups(self) -> dict[str, list[KnownLine]]:
        out: dict[str, list[KnownLine]] = {}
        for line in self.lines:
            out.setdefault(line.group_key, []).append(line)
        return out

    def xbrl_lines(self) -> list[KnownLine]:
        return [line for line in self.lines if line.concepts]

    def live(self) -> list[KnownLine]:
        return [line for line in self.lines if not line.retired]

    def line(self, group_key: str, kpi_key: str) -> KnownLine | None:
        return next((l for l in self.lines if (l.group_key, l.kpi_key) == (group_key, kpi_key)), None)

    def labelled(self, group_key: str) -> dict[str, KnownLine]:
        """The group's lines by each label they were printed or tagged with (normalized)."""
        return {normalized(name): l for l in self.lines if l.group_key == group_key and not l.retired for name in l.labels}


# --- what discovery finds ---------------------------------------------------------------------------------------------

@dataclass
class Reading:
    """One printed figure of a discovery: its period, value as printed at its scale, and the evidence that reads it."""
    fiscal_year: str
    fiscal_period: str
    period_end: str
    value: object                      # exact (Decimal or int)
    evidence: tuple = ()               # Evidence records (reproducible when the reader reopened them)
    documents: tuple = ()              # registrations of the documents the evidence cites
    role: str = "current"              # current | comparative | recast | supplement
    disclosed_at: str | None = None
    located: tuple = ()                # XBRL readings: the table cells their inline elements sit in (equivalence.Cell)


@dataclass
class Discovery:
    kind: str
    company_id: str
    signature: dict
    label: str
    group_key: str = ""
    measure: str = ""                  # revenue | operating_income | segment_profit | operating_statistic | ...
    entity_kind: str = ""              # segment | product | geography | brand | business
    document_ref: str | None = None
    readings: list[Reading] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)    # why held or unsupported, when it is
    status: str = "open"               # open | held | unsupported | carried
    detail: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"unknown candidate kind {self.kind}")

    @property
    def candidate_id(self) -> str:
        return candidate_id_of(self.company_id, self.kind, self.signature)

    def summary(self) -> dict:
        return {"label": self.label, "group_key": self.group_key, "measure": self.measure,
                "periods": [f"{r.fiscal_year}-{r.fiscal_period}" for r in self.readings], **self.detail}
