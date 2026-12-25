"""The issuer's own words about a line, found by code: sentences that name the line and state a kind of change (renamed,
moved or realigned, reclassified, a basis or accounting change, split, combined, begun, ended, corrected) or that it did
not change, and the sentences that define what a line includes.

A statement is a candidate for evidence, never a decision: `resolver` decides what a set of statements establishes. A
keyword without the line's name is no statement about the line; the line's name without a change word is none either.
Patterns are generic issuer phrasing (no company, ticker or line is named here)."""
from __future__ import annotations

import functools
import re
from dataclasses import dataclass

from .passages import Passage, SourceText, normalize

RENAME, UNCHANGED, SCOPE, MEMBERSHIP, BASIS = "rename", "unchanged", "scope", "membership", "basis"
SPLIT, MERGE, BEGUN, ENDED, CORRECTION, REVISED = "split", "merge", "begun", "ended", "correction", "revised"
REPLACE = "replace"

_CUES = {
    RENAME: r"\brenam(?:ed|ing|e)\b|\bformerly\b|\bchanged (?:the|its|our) names?\b|\bname changes?\b|"
            r"\bnow (?:referred to|known|called|named) as\b|\bpreviously (?:referred to|called|named|titled|known) as\b|"
            r"\brebrand(?:ed|ing)?\b|\bpreviously reported as\b",
    UNCHANGED: r"\bno (?:changes?|impact|effect) (?:to|on|in) (?:the |our |its )?(?:composition|scope|operations?|business(?:es)?|"
               r"activities|structure|reporting|basis|measurement|financial|historical|previously|segment|results|amounts|"
               r"definition|revenues?|net sales|operating income|income|profit|EBITD?A)\b|"
               r"\b(?:did|does|do|will) not (?:change|impact|affect|alter|modify|have an? (?:impact|effect) on|"
               r"(?:result in|represent) (?:any )?(?:changes?|impact|effect) (?:to|on|in)) "
               r"(?:the |our |its |the company's )?(?:operating |reportable )?(?:composition|scope|operations?|business(?:es)?|products?|services?|activities|structure|reporting|basis|"
               r"measurement|historical|previously|segment|segments|financial|results|amounts|definition|revenues?|net sales|"
               r"operating income|income|profit|EBITD?A)\b|"
               r"\b(?:composition|scope|operations?|business(?:es)?|activities|definition|basis|revenues?|net sales|"
               r"operating income|segment)\b[^.;]{0,40}?\b(?:did|does|do|will) not (?:change|alter)\b|"
               r"\b(?:name|label|title) change only\b|\bonly (?:a |the )?(?:name|label|title)(?: change)?\b|"
               r"\b(?:solely|merely) a (?:name|label|title) change\b|\bonly the (?:name|label) changed\b|"
               r"\b(?:same|identical) (?:business(?:es)?|activities|operations?|scope|composition|definition|underlying business|"
               r"reporting basis)\b|"
               r"\bwithout (?:any )?(?:changes?|alteration) (?:to|in) (?:its |the |our )?(?:composition|scope|operations?|"
               r"business(?:es)?|definition|basis|measurement)\b|"
               r"\b(?:is|are|was|were|remains?|remained) (?:otherwise )?(?:unchanged|the same)\b|\botherwise unchanged\b|"
               r"\bno (?:underlying|other|substantive) changes?\b",
    # Moving words count when they move business between lines ("moved X from our A segment into B"), not when control
    # of a good is "transferred to customers".
    SCOPE: r"\b(?:moved|transferred|shifted|reallocated)\b(?! to (?:the |our )?customers?)(?=.*\b(?:segments?|from\b.{0,80}\b(?:to|into)\b))|"
           r"\b(?:realigned|reorganized|reorganised|realignment|reorganization|reorganisation)\b|"
           r"\bnow (?:include|includes|included|reflects?|comprises?|consists? of)\b|\bto include\b|\badditionally includes?\b|"
           r"\b(?:now|became) part of\b(?=.{0,80}\b(?:segments?|groups?|divisions?|business(?:es)?|category|revenues?)\b)|"
           r"(?<!\bwith the )(?<!\bsince the )\b(?:inclusion|addition) of\b(?=.{0,100}\b(?:segments?|reportable|recast|realign|reorganiz|scope|definition|results|business(?:es)?|operations?|into|within|in\s+(?:the|our))\b)|"
           r"\bexpanded (?:to include|the scope|its scope|the definition)\b|"
           r"\bno longer includes?\b|\bpreviously (?:included|presented|recorded|reported) (?:in|within|as part of|under)\b|"
           r"\bconform(?:ed|s)? (?:to|with) (?:the )?current(?:[- ]year| period| quarter)?(?:'s)? segment|"
           r"\b(?:classified|reclassified|presented|reported) as discontinued operations?\b|\bprior to the (?:divestiture|sale|disposition)\b",
    # Membership or hierarchy: a line moved between groups, or no longer a reportable segment while still shown.
    MEMBERSHIP: r"\breclassif(?:y|ied|ies|ication|ications)\b|\bnow (?:reported|presented) (?:in|within|as part of|under)\b|"
                r"\b(?:will be |is |are )?included in (?:our |the )?[\w\s&'-]{2,60}? segment rather than\b|"
                r"\bconform(?:ed|s)? (?:to|with) (?:the )?current(?:[- ]year| period| quarter)?(?:'s)? presentation|"
                r"\bno longer (?:considered |deemed )?(?:to be )?(?:a |an )?reportable segments?\b|"
                r"\b(?:presented|reported|shown) (?:below|outside(?: of)?|apart from) (?:the |our )?reportable segments?\b",
    # A basis word alone describes a policy ("we report revenues on a gross basis"); a basis change also says it changed.
    BASIS: r"(?=.*\b(?:adopt(?:ed|ion|ing)|chang(?:e|ed|es|ing)|modif(?:ied|ying|ies)|revis(?:ed|ing)|updat(?:ed|ing)|"
           r"now|no longer|previously|beginning|starting|effective|retrospective(?:ly)?|"
           r"recast|restat(?:ed|ement)|transition(?:al)?)\b)(?=.*(?:\binter-?segment\b|\bexternal (?:customers?|revenues?|net sales)\b|"
           r"\bASU\s?(?:No\.\s?)?\d{4}-\d{2}\b|\bASC\s?\d{3}\b|\bTopic \d{3}\b|\bfully phased-in\b|\bon a (?:gross|net) basis\b|"
           r"\b(?:allocation )?methodology\b|\b(?:cost|expense|overhead|shared)s? allocations?\b|\bcorporate overhead\b|"
           r"\bshared services\b|\b(?:stock|share)-based compensation\b|"
           r"\badjusted EBITD?A\b|\baccounting (?:principle|standard|policy|method)\b|"
           r"\bnew (?:accounting )?(?:standard|guidance)\b|\bmeasures? of (?:segment )?(?:operating )?(?:profit|performance|profitability)\b|"
           r"\bsegment (?:operating )?(?:profitability|performance) measures?\b|\bprofit(?:ability)? measures?\b|"
           r"\bbasis of (?:presentation|measurement|allocation|accounting)\b))|"
           r"\breclassif(?:ication|ied|y|ying)\b.{0,150}\bfrom\b.{0,60}\b(?:cost of (?:revenues?|sales|goods sold)|expenses?)\b.{0,40}\bto\b.{0,60}\b(?:revenues?|net sales)\b|"
           r"\breclassif(?:ication|ied|y|ying)\b.{0,150}\bfrom\b.{0,60}\b(?:revenues?|net sales)\b.{0,40}\bto\b.{0,60}\b(?:cost of (?:revenues?|sales|goods sold)|expenses?)\b",
    SPLIT: r"\b(?:split|separated|divided|broken|reorganized|disaggregated) (?:\w+ ){0,6}?into (?:two|three|four|five|separate)\b|"
           r"\bsplit (?:into|between|out)\b|\bseparated (?:into|out)\b|\bdivided into\b|\bbroken (?:out|down) into\b|\bdisaggregated into\b|"
           r"\b(?:will be|became|becomes|is now|as) (?:a )?separate (?:reportable |operating )?segments?\b",
    # "combined" alone is everyday wording ("combined revenue"): it counts when it joins named lines.
    MERGE: r"(?i:(?<!-)\bcombin(?:ed|es|ing|ation of)) (?:[Tt]he |[Oo]ur |[Ii]ts )?[A-Z]|(?i:\bmerg(?:ed|es|ing)\b|"
           r"\bconsolidated (?:(?:the |its |our )?.{0,80}? )?(?:into|under)\b|"
           r"\baggregated (?:the |our |its )?.{0,60}\band\b.{0,60} (?:with|into)\b|"
           r"\bbrought together\b|\bcombined into\b|\bcombination of\b.{0,200}\binto\b|"
           r"\b(?:reported|presented|managed) together as\b|\bcombined to form\b)",
    BEGUN: r"\bbegan (?:reporting|to report|disclosing|to disclose|presenting|to present|recognizing|to recognize)\b|"
           r"\bcommenced (?:reporting|recognizing)\b|\bnew(?:ly)? (?:reportable |operating )?segments?\b|\bnewly (?:created|formed|established)\b",
    ENDED: r"\bno longer (?:report|reports|reported|present|presents|disclose|discloses|separately)\b|"
           r"\bno longer (?:considered |deemed )?(?:to be )?(?:a |an )?(?:reportable|separate)\b|"
           r"\beliminated as (?:a |an )?(?:reportable |operating |business )?segments?\b|"
           r"\bsold (?:our |its |the )?.{0,100}\b(?:through the date of sale|previously reported within)\b|"
           r"\bcompleted the (?:sale|divestiture|separation|spin-?off) of (?:our |its |the )?(?:controlling ownership (?:interest )?in )?(?:our |its |the )?[\w\s&'-]{2,60}?(?:segment|business)\b|"
           r"\b(?:excluded|removed)\b.{0,80}\bfrom (?:both )?(?:continuing operations|segment results)\b|"
           r"\b(?:classified|reclassified|presented|reported) as (?:a )?discontinued operations?\b",
    # Successors that take a predecessor's place ("A, B and C (replacing the previous X segment)"): a shape only, decided by
    # how many lines each side names (`resolver._structural`), never a type by itself.
    REPLACE: r"\breplac(?:ing|es|ed)\s+(?:the\s+|our\s+|its\s+)?(?:previous|former|prior|legacy|old)\b|\b(?:replaced|superseded) by\b",
    CORRECTION: r"\b(?:errors?|misstatements?|immaterial corrections?|correction of)\b",
    REVISED: r"\brestat(?:ed|ement|ements|ing)\b|\bpreviously reported\b|\bretrospectively\b|\brevised\b|\brecast\b",
}
CUES = {kind: re.compile(pattern, 0 if kind == MERGE else re.I) for kind, pattern in _CUES.items()}
CHANGES = frozenset({SCOPE, MEMBERSHIP, BASIS, SPLIT, MERGE, BEGUN, ENDED})
PRIMARY = CHANGES | {RENAME, UNCHANGED, REVISED, REPLACE}

_DEFINES = r"(?:includes?|excludes?|consists? of|consist primarily of|comprises?|(?:is|are) comprised of|(?:is|are) composed of|represents?|" \
           r"primarily (?:of|from|includes?)|(?:is|are) generated (?:from|by)|(?:is|are) derived from|(?:is|are) made up of|" \
           r"(?:is|are) defined as|(?:is|are) calculated as|(?:is|are) measured as|" \
           r"provides?|offers?|manufactures?|delivers?|distributes?|refines?|sells?|markets?|" \
           r"focus(?:es|ed)? on|engag(?:es|ed)? in|operat(?:es|ed)? (?:in|through)|serves?|develops?|designs?|produces?)"
# A period's change explained (management's discussion): "revenues increased 50%, driven by ..." describes the period's
# figures, not the line's identity.
_VARIANCE = re.compile(r"\b(?:increased|decreased|grew|declined|rose|fell|improved)\b.{0,160}\b(?:driven|due to|primarily|"
                       r"as a result of|reflect|attributable|offset)\b|\b(?:this|the) (?:increase|decrease|growth|decline) "
                       r"(?:was|were|is) (?:driven|due|primarily|attributable)", re.I)
_STRUCTURAL = re.compile(r"\b(?:renamed|recast|reclassified|realigned|reorganized|moved|transferred|previously reported)\b", re.I)
_SUFFIX = re.compile(r"\s+(?:segment|net revenues?|revenues?|net sales|sales|operations)$", re.I)
# Names too common to be a line's own mention alone: they count only with a qualifier word beside them.
_GENERIC = frozenset({"other", "total", "all other", "corporate", "eliminations", "services", "products", "net", "us", "u.s.",
                      "international", "consumer", "commercial"})
# Names that are no line of their own (a bare column header, figure, or year): never a mention.
# Multi-word financial statement lines ("Operating income", "Net income", "Total revenues") are valid subjects.
_NOT_NAMES = re.compile(r"^(?:revenues?|sales|income|\(?[\d,.]+\)?|(?:fy|q[1-4])?\s*\d{4}|\(outflows\))$", re.I)
# A sentence about balance-sheet or tax items is no statement about a line's reported figures (unless the metric itself
# belongs to financial_position / assets or cost_expense; see `is_off_topic`).
_OFF_TOPIC = re.compile(r"\bgoodwill\b|\bintangible|\bincome tax|\bdeferred tax|\blease liabilit|\bshare-based|"
                        r"\bbalances (?:for|of|include)\b|\bfinance obligations?\b|\bpaid-in capital\b|\baccumulated deficit\b", re.I)
_POSITION_MEASURES = frozenset({"financial_position", "assets", "client_assets_and_flows", "cash_flow_and_capital"})
_COST_MEASURES = frozenset({"cost_expense"})
# Boilerplate that names a line in passing: a list of forward-looking topics or risks says nothing about the line.
_BOILERPLATE = re.compile(r"\bforward-looking statements?\b|\brisks? (?:relating|related) to\b", re.I)
# A blanket presentation note ("Certain prior year amounts have been reclassified to conform to the current year
# presentation") or GAAP OCI reclassification ("Amounts reclassified from comprehensive income") is about no segment
# line in particular: its words are read out before the sentence's kinds are taken.
_BLANKET = re.compile(
    r"\b(?:certain|all|prior[- ](?:year|period)s?'?)\b[^.;]{0,100}?\breclassif\w*\b[^.;]{0,160}?"
    r"\bconform\w*\s+(?:to|with)\s+(?:the\s+)?current\b[^.;]{0,40}?\bpresentations?\b|"
    r"\bamounts?\s+reclassified\s+(?:from|out\s+of)\s+(?:accumulated\s+other\s+)?comprehensive\s+income\b|"
    r"\bthis\s+(?:combined\s+)?(?:annual|quarterly)?\s*report\s+combines\b[^.;]*",
    re.I,
)
# Structural policy statements that are NOT period-over-period identity changes:
# 1. ASC 350 goodwill reporting-unit equivalence ("Our reporting units are the same as our reportable segments").
# 2. Static segment-inventory enumerations ("Historically, our business was divided into four reportable segments: ...")
#    or goodwill reporting-unit disaggregation ("segment is disaggregated into two reporting units").
_REPORTING_UNIT_SAME = re.compile(
    r"\breporting\s+units?\b[^.;]{0,40}\b(?:is|are|was|were)\s+(?:the\s+same\s+as|identical\s+to)\b[^.;]{0,40}\b(?:reportable|operating)?\s*segments?\b|"
    r"\b(?:reporting\s+units?|asset\s+groups?)\b[^.;]{0,40}\b(?:is|are|was|were)\s+the\s+same\s+as\s+(?:our|the)\s+(?:reportable|operating)\s+segments?\b",
    re.I,
)
_STATIC_SPLIT_FALSE = re.compile(
    r"\b(?:disaggregated|divided|broken\s+down|split)\s+into\s+(?:two|three|four|five|\d+|multiple|several)\s+reporting\s+units?\b|"
    r"\b(?:our|the)\s+(?:business|company|operations?)\s+(?:is|are|was|were)\s+(?:divided|organized|structured)\s+into\s+(?:two|three|four|five|six|\d+)\s+(?:reportable|operating|business)\s+segments?\b",
    re.I,
)
# Negated change clauses ("did not change ... CODM", "did not result in any changes to ... CODM",
# "The change in CODM did not change ...") must not fire BASIS via global lookahead — bounded at contrast/clause
# breaks so compound sentences like "renamed X to Y and modified our segment profitability measure..." still fire BASIS.
_CLAUSE_STOP = (
    r"(?=[.;]|,?\s*\b(?:but|however|although|whereas|while|except)\b|"
    r",?\s*\band\s+(?:we|the\s+company|beginning|starting|effective|chang\w*|modif\w*|adopt\w*|revis\w*|recast\w*|updat\w*)\b|$)"
)
_NEGATED_CHANGE_CLAUSE = re.compile(
    rf"\b(?:the\s+change\s+in\s+(?:CODM|chief\s+operating\s+decision\s+maker)\s+)?"
    rf"(?:did|does|do|will)\s+not\s+(?:change|impact|affect|alter|modify|result\s+in\s+(?:any\s+)?changes?\s+(?:to|in))\b.*?{_CLAUSE_STOP}|"
    rf"\bchanged\s+the\s+names?\s+of\b.*?{_CLAUSE_STOP}",
    re.I,
)
_ON_TOPIC = re.compile(r"\b(?:revenues?|net sales|results|operating income|segment (?:profit|income|performance|operating)|"
                       r"EBITD?A)\b", re.I)
_OFF_TOPIC_COST_EXEMPT = re.compile(r"\b(?:share-based|stock-based|income tax|deferred tax|lease liabilit|depreciation|"
                                    r"operating expenses?|cost of (?:revenue|sales)|R&D|SG&A|capex)\b", re.I)


def is_off_topic(text: str, measure: str | None = None, subject_kind: str | None = None) -> bool:
    """Subject/measure-aware off-topic filter (FDT-S2): never falsely rejects goodwill/tax/leases/balances/SBC for
    `financial_position` or `cost_expense` metrics."""
    if not _OFF_TOPIC.search(text):
        return False
    if _ON_TOPIC.search(text):
        return False
    if measure in _POSITION_MEASURES:
        return False
    if measure in _COST_MEASURES and _OFF_TOPIC_COST_EXEMPT.search(text):
        return False
    return True
# Words that may follow a one-word line name without making a longer proper name ("Automotive Segment", "Casino Revenues").
_STRUCTURE_WORDS = r"(?:Segments?|Revenues?|Net|Sales|Business(?:es)?|Groups?|Divisions?|Operations|Operating|Income|Profit|" \
                   r"Reportable|Results|EBITD?A|Margin|Category|Line|Products?|Services|And|Or|In|The|For|Of)"
_QUALIFIER = r"(?:\s+(?:segment|revenues?|net revenues?|sales|category|line|business|group|reportable segment))"


def kinds_of(text: str) -> frozenset[str]:
    """The kinds of statement the text makes, blanket presentation notes read out (they name no line's change)."""
    cleaned = _BLANKET.sub(" ", text)
    found = {kind for kind, pattern in CUES.items() if pattern.search(cleaned)}
    if UNCHANGED in found and _REPORTING_UNIT_SAME.search(cleaned):
        found.discard(UNCHANGED)
    if SPLIT in found and _STATIC_SPLIT_FALSE.search(cleaned):
        found.discard(SPLIT)
    if BASIS in found:
        stripped = _NEGATED_CHANGE_CLAUSE.sub(" ", cleaned)
        if not CUES[BASIS].search(stripped):
            found.discard(BASIS)
    return frozenset(found)


def defines(text: str, line: "Line | None" = None, measure: str | None = None) -> bool:
    """Whether the sentence says what a line includes: the line's name, then (within a few words) a defining verb."""
    names = line.found_in(text) if line is not None else ()
    if line is None:
        return bool(re.search(rf"\b{_DEFINES}\b", text, re.I))
    if is_off_topic(text, measure) or (
        measure not in _POSITION_MEASURES and re.search(r"\bassets\b", text, re.I)
        and not _ON_TOPIC.search(text)
    ):
        return False
    if _VARIANCE.search(text) and not _STRUCTURAL.search(text):
        return False
    folded = normalize(text)
    # "X includes our Y business" defines X; "X EBITA includes $5 million of ..." states an amount, not what X is.
    for name in names:
        # Multi-word names match case-insensitively (same as `_pattern`); one-word names preserve case unless + "segment".
        base = rf"(?i:{re.escape(name)})" if " " in name else re.escape(name)
        for named in (base, rf"(?i:{re.escape(name)})\s+segment"):
            match = re.search(rf"{named}.{{0,60}}?\b(?i:{_DEFINES})\b", folded)
            if match and not re.search(r"[$€£¥]|\bRMB\b|\d", folded[match.end():match.end() + 30]):
                return True
        codm = re.search(rf"\b(?:(?:evaluate|assess)\w*\s+(?:our\s+|segment\s+)?performance\s+based\s+on|"
                         rf"(?:primary\s+)?measure\s+of\s+segment\s+(?:profit|loss|performance|profitability))\b.{{0,50}}?{base}",
                         folded, re.I)
        if codm and not re.search(r"\b(?:not|no longer|rather than|instead of|other than|unlike)\b",
                                  folded[max(0, codm.start() - 25):codm.end()], re.I) \
                and not re.search(r"[$€£¥]|\bRMB\b|\d", codm.group(0)):
            return True
    return False


def label_parts(label: str) -> list[str]:
    """A side's names: "Americas / EMEA / APAC" is three lines; each name as printed (typography folded), and a name
    with a trailing qualifier in parentheses ("Diabetes (reportable segment)") or trailing `, net` also without it."""
    out = []
    for part in (normalize(p) for p in re.split(r"\s+/\s+", label or "")):
        bare = re.sub(r"\s*\(.*$", "", part).strip()
        net_bare = re.sub(r",\s*net$", "", bare, flags=re.I).strip()
        # "Frito-Lay North America (FLNA)": the issuer's own short form in parentheses is the line's name too.
        short = re.search(r"\(([A-Z][A-Z&]{1,7})\)\s*$", part)
        candidates = [part]
        if bare != part:
            candidates.append(bare)
        if net_bare and net_bare not in candidates:
            candidates.append(net_bare)
        if short and short.group(1) not in candidates:
            candidates.append(short.group(1))
        for abbr, full in ((r"\bLAE\b", "loss adjustment expenses"),
                           (r"\bSG&A\b", "selling, general and administrative"),
                           (r"\bR&D\b", "research and development")):
            expanded = re.sub(abbr, full, bare)
            if expanded != bare and expanded not in candidates:
                candidates.append(expanded)
        for name in candidates:
            if len(name) >= 2 and re.search(r"[A-Za-z]", name) and not _NOT_NAMES.match(name) and name not in out:
                out.append(name)
    return out


def core(name: str) -> str:
    """A name compared as one line: without its measure word, case or the "&"/"and" spelling ("Google other revenues"
    and "Google other" are one line's names; "Evergreen & Emerging" is "Evergreen and Emerging")."""
    text = _SUFFIX.sub("", normalize(name)).strip() or normalize(name)
    return " ".join(re.sub(r"\s*&\s*", " and ", text).lower().split())


def _spelled(core_name: str) -> str:
    """The name as a pattern: "&" and "and" interchangeable, any spacing between words, singular/plural revenue/sale."""
    words = [re.escape(w) for w in re.split(r"\s*(?:&|\band\b)\s*", core_name)]
    pat = r"\s*(?:&|and)\s*".join(w.replace(r"\ ", r"\s+") for w in words)
    return re.sub(r"\b(revenue|sale)s?$", r"\1s?", pat, flags=re.I)


@functools.lru_cache(maxsize=4096)
def _pattern(name: str) -> re.Pattern | None:
    stem = _SUFFIX.sub("", name).strip() or name
    if len(stem) < 3 and stem.lower() not in ("us",):
        return None
    if stem.lower() in _GENERIC or stem.lower() in ("product", "service"):
        if stem == name:      # a bare generic name: with a qualifier ("Other segment") OR explicitly quoted ("Other")
            return re.compile(rf"(?<![\w-]){re.escape(stem)}{_QUALIFIER}\b|[\"']{re.escape(stem)}[\"']")
        return re.compile(rf"(?<![\w-]){_spelled(name)}(?![\w-])", re.I)
    # A one-word name is matched as the issuer capitalizes it ("Casino", not "casino"), and not as the first word of a
    # longer proper name ("Raytheon" is not "Raytheon Missiles & Defense"; "Google" is not "Google Cloud"): a
    # capitalized word after it other than a measure or structure word makes another name. A longer name matches in any
    # case ("U.S. stores segment" names "U.S. Stores").
    if " " in stem:
        return re.compile(rf"(?<![\w-]){_spelled(stem)}(?![\w-])", re.I)
    return re.compile(rf"(?<![\w-]){_spelled(stem)}(?![\w-])(?!\s+(?!{_STRUCTURE_WORDS}\b)[A-Z][a-z])")


@dataclass(frozen=True)
class Line:
    """One side of a transition: its names (labels, aliases, row labels), and which names spell one line ("Frito-Lay
    North America (FLNA)", "Frito-Lay North America" and "FLNA" are one line; "Americas / EMEA" are two)."""
    names: tuple[str, ...]
    parts: tuple[tuple[str, ...], ...] = ()

    @classmethod
    def of(cls, *labels: str) -> "Line":
        seen: dict[str, None] = {}
        parts: list[tuple[str, ...]] = []
        for label in labels:
            for piece in re.split(r"\s+/\s+", label or ""):
                names = tuple(label_parts(piece))
                cores = {core(n) for n in names}
                same = next((i for i, p in enumerate(parts) if cores & {core(n) for n in p}), None)
                if same is not None:      # another spelling of a line already named (a row label beside the label)
                    parts[same] = tuple(dict.fromkeys(parts[same] + names))
                elif names:
                    parts.append(names)
                for name in names:
                    seen.setdefault(name, None)
        return cls(tuple(seen), tuple(parts))

    def count(self, found: tuple[str, ...]) -> int:
        """How many of the side's lines the found names spell (one line however many of its spellings are found)."""
        if not self.parts:
            return len({core(name) for name in found})
        return sum(any(name in found for name in part) for part in self.parts) + \
            len({core(name) for name in found if not any(name in part for part in self.parts)})

    def found_in(self, text: str) -> tuple[str, ...]:
        folded = normalize(text)
        return tuple(name for name in self.names if (p := _pattern(name)) is not None and p.search(folded))

    @property
    def cores(self) -> frozenset[str]:
        return frozenset(core(name) for name in self.names)

    def spans(self, text: str) -> list[tuple[int, int]]:
        folded = normalize(text)
        return [m.span() for name in self.names if (p := _pattern(name)) is not None for m in p.finditer(folded)]


@dataclass(frozen=True)
class Statement:
    """An issuer sentence that names the line (old or new side) and states a kind of change or continuity."""
    passage: Passage
    kinds: frozenset[str]
    old: tuple[str, ...]
    new: tuple[str, ...]

    separate: bool = True        # an old and a new mention that are not one inside the other

    @property
    def names_both(self) -> bool:
        """Whether the sentence names the old and the new line apart ("Google other" inside "Google other revenues" is
        one mention, not two)."""
        return bool(self.old) and bool(self.new) and {core(n) for n in self.old} != {core(n) for n in self.new} \
            and self.separate

    @property
    def changes(self) -> frozenset[str]:
        return self.kinds & CHANGES


_ALIAS_STOP = frozenset({
    "USD", "EUR", "GBP", "JPY", "RMB", "GAAP", "ASC", "ASU", "FASB", "SEC", "NYSE", "NASDAQ",
    "CODM", "EBITDA", "EBIT", "EPS", "ARR", "FY", "Q1", "Q2", "Q3", "Q4", "US", "UK", "EU",
    "NO", "INC", "LLC", "LP", "CO", "CORP", "LTD", "PLC", "THE", "AND", "FOR", "ALL",
})
_ALIAS_GENERIC_NOUNS = frozenset({
    "segment", "segments", "business", "businesses", "company", "division", "divisions", "group", "groups",
    "unit", "units", "operations", "operation", "revenues", "revenue", "sales", "income", "profit",
    "combined", "our", "its", "their", "line", "lines", "category", "categories", "platform", "products", "services",
})


@functools.lru_cache(maxsize=32)
def _paren_text(source_sha: str, raw: bytes, url: str) -> str:
    """Normalized sentences containing parentheses in `source` (bounded LRU, avoids caching full filings per line)."""
    from .passages import _cached_sentences
    return normalize(" ".join(s for _, _, s in _cached_sentences(source_sha, raw, url) if "(" in s))


@functools.lru_cache(maxsize=128)
def _declared_aliases(source_sha: str, raw_key_text: str, line_names: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    """Find `(original_name, declared_alias)` pairs explicitly defined by the issuer for ONE line
    (e.g. `Alpha Precision ("AP")` or `Beta Digital ("Digital")`), rejecting collective multi-line aliases
    and generic/lowercase nouns."""
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for name in line_names:
        stem = _SUFFIX.sub("", name).strip() or name
        if " " not in stem or len(stem) < 6:
            continue
        # Case-insensitive on the line stem only; the declared alias MUST start with an uppercase letter.
        pat = re.compile(
            rf"(?<![\w-])(?i:{_spelled(stem)}(?:\s+(?:reportable|operating|business))?(?:\s+segments?)?)"
            rf"\s*\(\s*(?i:(?:or\s+|the\s+)?)[\"'](?P<abbr>[A-Z][A-Za-z0-9& -]{{1,22}})[\"']\s*\)"
        )
        for m in pat.finditer(raw_key_text):
            abbr = m.group("abbr").strip()
            low = abbr.lower()
            if not abbr or abbr.upper() in _ALIAS_STOP or low in _GENERIC or low in _ALIAS_GENERIC_NOUNS:
                continue
            if _NOT_NAMES.match(abbr) or len(abbr) < 2 or abbr in line_names or abbr in seen:
                continue
            seen.add(abbr)
            pairs.append((name, abbr))
    return tuple(pairs)


def with_document_aliases(source: SourceText, line: Line) -> Line:
    """Augment `line` with abbreviations explicitly declared by the issuer inside `source`, preserving `parts`
    cardinality so `(Full Name, Acronym)` still counts as one line."""
    if not line.names:
        return line
    ptext = _paren_text(source.sha256, source.raw, source.url)
    if not ptext:
        return line
    pairs = _declared_aliases(source.sha256, ptext, line.names)
    if not pairs:
        return line
    by_name: dict[str, list[str]] = {}
    for orig, abbr in pairs:
        by_name.setdefault(orig, []).append(abbr)
    new_names = list(line.names)
    new_parts: list[tuple[str, ...]] = []
    for part in (line.parts or tuple((n,) for n in line.names)):
        extra = [a for n in part for a in by_name.get(n, ()) if a not in part]
        new_parts.append(part + tuple(dict.fromkeys(extra)))
        for a in extra:
            if a not in new_names:
                new_names.append(a)
    return Line(tuple(new_names), tuple(new_parts))


def find_statements(source: SourceText, old: Line, new: Line, *, measure: str | None = None) -> list[Statement]:
    """Every sentence of the document that names a side's line and states a change, continuity or revision. A sentence
    that names a line is read with the next sentence of its paragraph when that one names no line, refers back to it
    ("this change", "the change", "as a result") and states a change ("We renamed X to Y. The change of our segments'
    names reflects the inclusion of Canada."): the quotation is both. A next sentence with a subject of its own ("a
    product line moved from A to B") is not about the line."""
    old_a, new_a = with_document_aliases(source, old), with_document_aliases(source, new)
    found = []
    sentences = list(source.sentences())
    for position, (block_id, index, sentence) in enumerate(sentences):
        on_old, on_new = old_a.found_in(sentence), new_a.found_in(sentence)
        if not (on_old or on_new):
            continue
        text, kinds = sentence, kinds_of(sentence)
        following = sentences[position + 1] if position + 1 < len(sentences) else None
        if following is not None and following[0] == block_id and not old_a.found_in(following[2]) \
                and not new_a.found_in(following[2]) and kinds_of(following[2]) & (CHANGES | {UNCHANGED}) and _ANAPHORA.match(following[2]):
            text, kinds = f"{sentence} {following[2]}", kinds | kinds_of(following[2])
        if UNCHANGED in kinds and _OTHER_UNCHANGED.search(text):
            kinds -= {UNCHANGED}    # "margins remain unchanged" says nothing about the line's own identity
        if not kinds & PRIMARY:     # a correction word alone ("errors" in a risk factor) states nothing about a line
            continue
        if is_off_topic(text, measure):
            continue
        if _BOILERPLATE.search(text):
            continue
        if _VARIANCE.search(text) and not _STRUCTURAL.search(text):
            continue
        olds, news = old_a.spans(sentence), new_a.spans(sentence)
        separate = any(not (a < d and c < b) for a, b in olds for c, d in news)
        found.append(Statement(source.sentence_passage(block_id, index, text), kinds, on_old, on_new, separate))
    return found


# "Unchanged" said of another quantity than the line (its margins, prices or rates), not of the line.
_OTHER_UNCHANGED = re.compile(r"\b(?:margins?|prices?|rates?|percentages?|costs?)\b[^.;]{0,40}\b(?:remain(?:s|ed)?|is|are|was|"
                              r"were) (?:otherwise )?(?:unchanged|the same)\b", re.I)


# A sentence that continues the previous one's subject: it opens by referring back to it.
_ANAPHORA = re.compile(r"^(?:\W*)(?:(?:this|these|that|those|such|the) (?:\w+ ){0,3}?(?:changes?|realignments?|reorganizations?|"
                       r"renam\w*|transfers?|moves?|reclassifications?|updates?|names?)\b|as a result\b|consequently\b|accordingly\b|"
                       r"(?:it|they|this|these) (?:now |also |additionally )?\w+|"
                       r"(?:all )?(?:prior[- ]period|prior[- ]year|comparative|historical|previously reported)s? (?:\w+ ){0,4}?"
                       r"(?:ha(?:s|ve) been|(?:was|were|is|are)) (?:\w+ )?(?:recast|reclassified|restated|revised|conformed|updated))", re.I)


# A statement about every line of a breakdown ("segment revenue is now presented before inter-segment adjustments").
_GROUP = re.compile(r"\bsegment (?:revenues?|reporting|results|information|adjusted|operating (?:income|profit|loss)|profit(?:ability)?|performance|measures?)\b|"
                    r"\breportable segments?\b|\bsegment structure\b|\b(?:CODM|chief operating decision maker)\b", re.I)
# Boilerplate FASB/ASU disclosure-only pronouncement summaries (e.g. ASU 2023-07 incremental disclosures) are not a
# measurement or basis change unless the sentence itself states a change in measurement, allocation, or basis.
_DISCLOSURE_PRONOUNCE = re.compile(
    r"\b(?:recent accounting pronouncements?|FASB issued|improvements to reportable segment disclosures|"
    r"requires? (?:enhanced |incremental |additional )?disclosures?)\b", re.I)
_ACTUAL_MEASURE_CHANGE = re.compile(
    r"\b(?:chang(?:ed|es|ing)|modif(?:ied|ies|ying)|revis(?:ed|ing)|recast|began|begun)\b.{0,80}"
    r"\b(?:measure|basis|methodology|allocat\w*|inter-?segment|gross|net|profit(?:ability)?)\b", re.I)


def find_group_statements(source: SourceText, old: Line, new: Line) -> list[Statement]:
    """Sentences stating a change to a whole breakdown that name neither line: candidates for every line of the group,
    which apply to a line only once its membership in the group is established."""
    old_a, new_a = with_document_aliases(source, old), with_document_aliases(source, new)
    found = []
    for block_id, index, sentence in source.sentences():
        kinds = kinds_of(sentence)
        if not kinds & CHANGES or not _GROUP.search(sentence) or old_a.found_in(sentence) or new_a.found_in(sentence):
            continue
        if _DISCLOSURE_PRONOUNCE.search(sentence) and not _ACTUAL_MEASURE_CHANGE.search(sentence):
            continue
        found.append(Statement(source.sentence_passage(block_id, index, sentence), kinds, (), ()))
    return found


def find_definitions(source: SourceText, line: Line, limit: int = 3, *, measure: str | None = None) -> list[Passage]:
    """Sentences that say what the line includes (its definition as the issuer printed it), first ones first."""
    line_a = with_document_aliases(source, line)
    found = []
    for block_id, index, sentence in source.sentences():
        if defines(sentence, line_a, measure=measure):
            found.append(source.sentence_passage(block_id, index, sentence))
            if len(found) >= limit:
                break
    return found
