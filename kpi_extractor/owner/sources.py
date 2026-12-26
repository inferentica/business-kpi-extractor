"""Where each line of an owner-built list comes from: business_kpi_specs.sources, one mapping per line.

A line has up to two code sources, and the refresh follows nothing else:
- `release`: a cell of its earnings release's table (8-K exhibit): the table's anchor text, the row's label, the column
  the quarter is in, and the table's scale.
- `report`: its 10-Q / 10-K, either an XBRL fact (concepts, the exact member set, wrapper members to ignore) or a cell
  of a table in the report (as `release`).
- `interim`: a foreign filer's interim 6-K report, where it differs from `report`: Nebius's quarters are a table of
  its "Operating and Financial Review" 6-K, its 20-F years XBRL facts. Without one, an interim report is read by
  `report` (Arm's 6-Ks carry the same XBRL as its 20-F).
- `text` (schema version 2, owner/text_source.py): a sentence of the release or report, found by the words that stand
  before its figure, with the figure's unit and scale words. It is read only once `enabled`, which a passing replay
  over the line's stored quarters allows (no wrong reading); until then the line is read by hand as before.
A line with none of these (`hand` says why: Dell's AI orders are a sentence in the CEO's comment, not a table cell) goes
to the hand-reading queue each new quarter. So does a line with no mapping at all. Mappings stored before version 2 have
no `text` and parse as they always did.

A group's total is one source per side (`release_total`, `report_total`). Where a release prints only a consolidated
total that holds a row no line stores, `release_remainder` names that row, read from the total's table:
    "groups": {"segment_income": {
      "release_total": {"kind": "table", "anchor": "SEGMENT REVIEW", "row": "Total Segment EBITDA", "scale": 1e6},
      "release_remainder": [{"kind": "table", "anchor": "SEGMENT REVIEW", "section": "Segment EBITDA", "row": "Other",
                             "scale": 1e6}]}}

Example (Dell's ISG AI-optimized servers):
    "isg_lines.isg_ai_servers": {
      "release": {"kind": "table", "anchor": "Segment Information", "row": "AI-Optimized Servers", "scale": 1e6},
      "report": {"kind": "xbrl", "concepts": ["Revenues"],
                 "members": {"StatementBusinessSegmentsAxis": "InfrastructureSolutionsGroupMember",
                             "ProductOrServiceAxis": "AIOptimizedServersAndNetworkingMember"},
                 "ignore": ["OperatingSegmentsMember"]}}
"""
from __future__ import annotations

import hashlib
import json
from itertools import product
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .text_patterns import pattern_problem

# What a figure covers: the period's own three months, the fiscal year to date (a Q3 report's nine months, which
# Q4 = FY - nine months needs), the whole fiscal year, or a balance at the period's end (backlog, subscribers).
Duration = Literal["quarter", "ytd", "fy", "instant"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class XbrlSource(_Strict):
    kind: Literal["xbrl"] = "xbrl"
    # Local names ("Revenues"); the line's value is the one figure they give (two concepts giving two figures: ambiguous).
    concepts: list[str] = Field(min_length=1)
    # The fact's dimensions, exactly (axis local name -> member local name), once wrapper members are dropped; {} is the
    # concept with no dimension (the consolidated total).
    members: dict[str, str] = Field(default_factory=dict)
    # Other names the filer tags the same line's member with, by the name in `members`: Agilent's 10-Ks tag the end market
    # its 10-Qs call ChemicalandEnergyMarketMember as ChemicalAndAdvancedMaterialsMarketMember, under one printed label.
    # Owner evidence (the printed label and heading), never a guess from equal figures. Left out of the JSON when empty.
    aliases: dict[str, list[str]] = Field(default_factory=dict, exclude_if=lambda value: not value)
    # Wrapper members the filer may or may not add around the same figure ("OperatingSegmentsMember" on Dell's segment
    # facts, the ConsolidationItemsAxis's segment members): dropped before the member set is compared.
    ignore: list[str] = Field(default_factory=list)
    sign: Literal[1, -1] = 1
    # A balance (backlog) rather than a flow: an instant fact at the period's end.
    instant: bool = False
    # What the fact is multiplied by to give the stored figure: 100 for a percent line tagged as a fraction (SharkNinja's
    # ConcentrationRiskPercentage1 0.619 is the stored 61.9). Left out of the stored JSON when 1.
    scale: float = Field(default=1.0, exclude_if=lambda value: value == 1.0)

    @field_validator("scale")
    @classmethod
    def _positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("scale must be positive")
        return value

    @model_validator(mode="after")
    def _aliases_of_members(self) -> "XbrlSource":
        names = set(self.members.values())
        if unknown := set(self.aliases) - names:
            raise ValueError(f"aliases name members the source does not map: {sorted(unknown)}")
        others = [other for listed in self.aliases.values() for other in listed]
        if len(set(others)) != len(others) or names & set(others):
            raise ValueError("an alias is another name of one member only")
        return self

    def member_sets(self) -> set[frozenset]:
        """Every member set that is this line: its members, each under any of its names."""
        names = [[(axis, name) for name in (member, *self.aliases.get(member, []))] for axis, member in self.members.items()]
        return {frozenset(chosen) for chosen in product(*names)}


class TableSource(_Strict):
    kind: Literal["table"] = "table"
    # Text (a regular expression, case-insensitive) in the table's caption or the text before it: "Segment Information".
    anchor: str
    # The row that opens the rows searched (its label), when the label alone repeats in the table: Dell's "Corporate and
    # other" is in both the revenue and the operating income reconciliation.
    section: str | None = None
    # The caption row that opens the block searched, its label cell blank, where the table prints the same sections and
    # rows twice: Arch Capital's lines of business under "Net Premiums Written by Line of Business", then under "Net
    # Premiums Earned ..." (owner/table_blocks.py). Matched whole; `section` is then looked for inside the block.
    block: str | None = Field(default=None, exclude_if=lambda value: value is None)
    # The row's label, matched whole (case-insensitive; footnote markers like "(a)" dropped): "Total ISG net revenue".
    row: str
    # The column: by its header's date and duration ("Three Months Ended / October 30, 2026") when None, or this index.
    column: int | None = None
    # Text (a regular expression, case-insensitive) in the column's header when several columns share one date and
    # duration (a segment table with "United States | International | Total" under one "Three Months Ended" date).
    column_header: str | None = None
    # What the table's figures are in: 1e6 for "(in millions)". A table declaring another scale is a basis change.
    scale: float = 1.0
    sign: Literal[1, -1] = 1
    instant: bool = False
    # What the row holds. "amount" (left out of the stored JSON): the table's figures at its declared scale. "count": a
    # figure the table's "in millions" does not cover, as printed times `scale` (Rivian's "Production volume" under
    # "(in millions, except production and delivery volumes)", Dollar Tree's store counts, its sales per square foot).
    # "percent": a percent cell as printed (4.6 for "4.6%", -10.1 for "(10.1)%"). Neither is checked against the table's
    # declared scale.
    unit: Literal["amount", "count", "percent"] = Field(default="amount", exclude_if=lambda value: value == "amount")
    # The column's duration where it is not the period's own: Dollar Tree's sales per square foot is printed under "52
    # Weeks Ended" in every quarter's release, so its quarter's figure is the 52 weeks to the quarter's end ("fy").
    span: Literal["quarter", "ytd", "fy"] | None = None

    @field_validator("scale")
    @classmethod
    def _positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("scale must be positive")
        return value


LineSource = Annotated[Union[XbrlSource, TableSource], Field(discriminator="kind")]

YEAR_WORD = "{fy}"  # in a phrase: the fiscal year being read ("In 2025, approximately 81% of our U.S. Government ...")
# Scale words a sentence's figure may carry, and what they multiply it by.
TEXT_SCALES = {"trillion": 1e12, "billion": 1e9, "bn": 1e9, "million": 1e6, "mn": 1e6, "thousand": 1e3}


class TextProvenance(_Strict):
    """Who chose the sentence, when, and where: the owner's reading the mapping was made from."""
    by: str
    at: str                           # ISO date
    accession: str | None = None
    document: str | None = None
    quote: str                        # the sentence as chosen, with its figure


class TextReplay(_Strict):
    """A replay of the mapping over the line's stored quarters (owner/text_source.py `replay_text_source`): what it read
    right, wrong, and could not read. It passes with no wrong reading and at least two right ones."""
    at: str
    code_version: str
    rule: str                         # the reading rule replayed (`text_rule_hash`)
    quarters: int
    matched: int
    wrong: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.wrong and self.matched >= 2


class TextSource(_Strict):
    """A figure in a sentence (schema version 2): the document it is in, the words standing just before it (lower case,
    as readers/anchor.py takes them), optionally a pattern its sentence must match too, which figure after those words
    it is (0: the first), and the unit and scale words printed with it ("$", "billion"; "%"), which give its scale."""
    kind: Literal["text"] = "text"
    schema_version: Literal[2] = 2
    document: Literal["release", "report", "interim"] = "release"
    phrase: list[str] = Field(default_factory=list)
    # Its wordings instead of a phrase, each a pattern naming its `figure` (and `direction`), for a figure no words stand
    # before or whose wording alternates (owner/text_patterns.py). Additive: left out of the JSON and the hash when none.
    patterns: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)
    sentence: str | None = None
    number: int = Field(default=0, ge=0)
    unit_words: list[str] = Field(default_factory=list)
    unit: Literal["amount", "count", "percent"] = "amount"
    sign: Literal[1, -1] = 1
    # The period words its sentence (or its document) must carry, as templates of the period read: {q} (1-4), {quarter}
    # (first ... fourth), {fy} (the fiscal year, 2026), {yy} (26); every one must be found, case aside ("{quarter}
    # quarter", "fiscal {fy}"). A sentence from another period's release is then refused, never read. Additive: none set
    # leaves the rule and its hash as they were.
    period_words: list[str] = Field(default_factory=list)
    period_scope: Literal["sentence", "document"] = "sentence"
    # The figure's sign is the sentence's own word for its direction ("grew 13%", "decreased 2% (5% increase in constant
    # currency)"): owner/text_direction.py. Additive like the period guard: unset leaves the rule and its hash as before.
    direction_words: bool = False
    # The nearest heading over the sentence must name the period read ("Fourth Quarter 2025 Financial Performance
    # Highlights", then "Full-Year 2025 ..."), for a release that words both alike (owner/text_headings.py). Additive.
    period_heading: bool = False
    provenance: TextProvenance
    replay: TextReplay | None = None
    enabled: bool = False

    @field_validator("phrase")
    @classmethod
    def _words(cls, phrase: list[str]) -> list[str]:
        words = [word for word in phrase if word != YEAR_WORD]
        if phrase and not words or any(not word.isalpha() or word != word.lower() for word in words):
            raise ValueError(f"a phrase is lower-case words, the fiscal year as {YEAR_WORD}")
        return phrase

    @field_validator("period_words")
    @classmethod
    def _period(cls, words: list[str]) -> list[str]:
        for word in words:
            try:
                word.format(q=1, quarter="first", fy="2026", yy="26")
            except (KeyError, IndexError, ValueError) as error:
                raise ValueError(f"period words use only {{q}}, {{quarter}}, {{fy}} and {{yy}}: {word!r}") from error
        return words

    @field_validator("unit_words")
    @classmethod
    def _units(cls, words: list[str]) -> list[str]:
        known = {"$", "us$", "nt$", "€", "£", "¥", "%", *TEXT_SCALES}
        if any(word.lower() not in known for word in words):
            raise ValueError(f"unit words are among {sorted(known)}")
        return [word.lower() for word in words]

    @model_validator(mode="after")
    def _one_way_to_find_it(self) -> "TextSource":
        if bool(self.patterns) == bool(self.phrase) or len(self.phrase) == 1:
            raise ValueError("a text source has a phrase of two words or more, or patterns, not both")
        if self.patterns and self.number:
            raise ValueError("a pattern names its figure: it takes no number")
        if problem := next(filter(None, map(pattern_problem, self.patterns)), None):
            raise ValueError(problem)
        return self

    @model_validator(mode="after")
    def _enabled_by_replay(self) -> "TextSource":
        if self.enabled and (self.replay is None or not self.replay.passed or self.replay.rule != text_rule_hash(self)):
            raise ValueError("a text mapping is enabled only by a passing replay of this very rule")
        return self

    @property
    def where(self) -> str:
        """The sentence it reads, in a note's words."""
        return "the sentence its patterns match" if self.patterns else f"the sentence after {' '.join(self.phrase)!r}"

    @property
    def scale(self) -> float:
        factor = 1.0
        for word in self.unit_words:
            factor *= TEXT_SCALES.get(word, 1.0)
        return factor


def text_rule_hash(source: TextSource) -> str:
    """The reading rule's fingerprint: what decides which figure is read, not who chose it or its replay."""
    rule = source.model_dump(include={"kind", "schema_version", "document", "phrase", "sentence", "number", "unit_words",
                                      "unit", "sign"})
    if source.period_words:      # only a guarded rule hashes its guard: every existing rule keeps its hash
        rule.update(period_words=source.period_words, period_scope=source.period_scope)
    if source.direction_words:
        rule.update(direction_words=True)
    if source.patterns:
        rule.update(patterns=source.patterns)
    if source.period_heading:
        rule.update(period_heading=True)
    return hashlib.sha256(json.dumps(rule, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def text_mapping_ref(line: str, source: TextSource) -> str:
    """`sources:v2:<line>@<rule hash>`: the mapping and version an owner refresh reading came from (evidence `mapping_ref`)."""
    return f"sources:v2:{line}@{text_rule_hash(source)[:16]}"


class LineRef(_Strict):
    """A group's total that is another line of the list in the same period: Dell's ISG lines add up to segments.isg."""
    kind: Literal["line"] = "line"
    line: str


TotalSource = Annotated[Union[XbrlSource, TableSource, LineRef], Field(discriminator="kind")]


class LineMapping(_Strict):
    release: TableSource | None = None
    report: LineSource | None = None
    interim: LineSource | None = None
    # A sentence the line is read from (owner/text_source.py), left out of the stored JSON when none.
    text: TextSource | None = Field(default=None, exclude_if=lambda value: value is None)
    # The sentence that gives the line's fiscal year, for a line whose quarters are read from sentences: in the Q4 release
    # ("In 2025, the Company delivered approximately $48 million in productivity savings") or the annual report
    # (owner/year_rows.py). It may be `text`'s own rule where that names its period by its heading. Left out when none.
    text_year: TextSource | None = Field(default=None, exclude_if=lambda value: value is None)
    # The owner's note that no filing prints the line: it is its table's total less the table's other lines, worked out
    # by code (owner/remainder_line.py). It has no source then. Left out when none.
    remainder: str | None = Field(default=None, exclude_if=lambda value: value is None)
    # Why the line has no code source: it is read by hand every quarter (the hand-reading queue).
    hand: str | None = None
    # A point-in-time figure (backlog, subscribers): its Q4 is read at the year's end, not derived, and is its FY row too
    # where the owner stores the year so (owner/year_rows.py).
    balance: bool = False
    # The owner's check that a source whose row (or fact) shares no word with the line is still the line's (MSTR's
    # "Crypto Asset Number Of Units Sale" for Bitcoins Sold): clears owner/validate.py's name check, never its others.
    named: str | None = None
    # The owner's note that the issuer re-bases the line's year-ago figure every period by its definition (FactSet's organic
    # ASV and organic revenues leave out the last twelve months' acquisitions, dispositions and currency, so each release
    # prints last year's figure anew): a year-ago column that differs from the stored first print is then no restatement
    # (owner/restated.py). Left out of the stored JSON when none.
    # A printed fourth quarter then stands however far FY less nine months is from it (owner/printed_fourth.py).
    rebased: str | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def _remainder_has_no_source(self) -> "LineMapping":
        if self.remainder is not None and any((self.release, self.report, self.interim, self.text, self.text_year, self.hand)):
            raise ValueError("a remainder line is worked out: it has no source of its own")
        return self


class GroupMapping(_Strict):
    # The total the group's lines add up to, in the release and in the report. Without one the group's figures stand on
    # their single cell or fact alone, except a breakdown's, which are held: a breakdown that cannot be tied is not served
    # unchecked.
    release_total: TotalSource | None = None
    # Rows of the release total's own table that the total holds and no line stores (ET's "All other", FOXA's "Corporate
    # and Other"): the lines plus these rows are the release total. Read only to tie the lines, never stored as figures
    # (owner/remainder.py). Left out of the stored JSON when empty.
    release_remainder: list[TableSource] = Field(default_factory=list, exclude_if=lambda value: not value)
    report_total: TotalSource | None = None
    # Facts the report total holds that no line stores (Micron's corporate costs, CorporateNonSegmentMember, in its
    # operating income): the lines plus these are the report total. Read only to tie the lines, never stored.
    report_remainder: list[XbrlSource] = Field(default_factory=list, exclude_if=lambda value: not value)
    # The total in a foreign filer's interim 6-K report, where it differs from `report_total` (as a line's `interim`).
    interim_total: TotalSource | None = None
    # Members of the lines' axes the filing may tag beside them that are not lines (eliminations, a subtotal): never
    # taken for a new segment.
    known_members: list[str] = Field(default_factory=list)
    # Whether 10-Ks give the group FY rows (breakdowns and flow metrics the 10-K prints for the year).
    fy_rows: bool = True


class OwnerSources(_Strict):
    version: Literal[1] = 1
    lines: dict[str, LineMapping] = Field(default_factory=dict)
    groups: dict[str, GroupMapping] = Field(default_factory=dict)
    # Where the mapping came from (the build script, a derivation run), for the owner's record.
    derived_from: str | None = None

    @field_validator("lines")
    @classmethod
    def _keys(cls, lines: dict) -> dict:
        for key in lines:
            if key.count(".") != 1 or not all(key.split(".")):
                raise ValueError(f"line key {key!r} is not group.kpi")
        return lines

    @model_validator(mode="after")
    def _one_remainder(self) -> "OwnerSources":
        groups = [key.split(".")[0] for key, line in self.lines.items() if line.remainder is not None]
        if twice := sorted({group for group in groups if groups.count(group) > 1}):
            raise ValueError(f"only one line of a table is its remainder: {twice}")
        return self

    def line(self, group: str, kpi: str) -> LineMapping | None:
        return self.lines.get(f"{group}.{kpi}")

    def group(self, group: str) -> GroupMapping:
        return self.groups.get(group) or GroupMapping()


def parse_sources(raw) -> tuple[OwnerSources, str | None]:
    """The stored mapping, or an empty one and why: a mapping that does not parse sends every line to the hand queue
    rather than the refresh guessing at it."""
    if not raw:
        return OwnerSources(), None
    try:
        return OwnerSources.model_validate(raw), None
    except ValidationError as error:
        return OwnerSources(), f"the stored line sources do not parse: {str(error).splitlines()[0][:200]}"
