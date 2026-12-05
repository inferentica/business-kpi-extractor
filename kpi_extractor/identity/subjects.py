"""The subjects of a move: which business or activity an issuer sentence moves, from which line, to which line (owner
ruling 2026-12-05, subject-aware REDEFINED vs RECLASSIFIED).

- RECLASSIFIED: an economic entity or activity changes its reporting membership or presentation hierarchy (the moved
  business itself: "we moved Advertising Cloud from Digital Experience into Publishing and Advertising").
- REDEFINED: the economic scope or measurement definition of the metric itself changes (each segment the business left
  or joined: Digital Experience and Publishing and Advertising).
- A metric reported on its own for the moved business keeps its identity when its definition is unchanged and the
  evidence says so: the move is a membership change of its entity, not a change of the metric.

A sentence is read by generic move shapes only (no company, ticker or line is named here): "moved/transferred X from A
to B", "X, previously reported in A, have been realigned to B", "A additionally includes X, previously reported in B",
"X ... became part of B", "X are now reported in B". A sentence without one of these shapes has no parsed move: its
subject is the line it names (the resolver's reading is unchanged). Nothing here decides a relationship."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .passages import normalize
from .statements import Line

MOVED, SOURCE, DESTINATION, NAMED = "moved", "source", "destination", "named"

_ARTICLE = r"(?:the|our|its|their|a|an|certain)\s+"
_VERB = r"(?:moved|moving|move|transferred|transferring|transfer|shifted|shifting|reallocated|reallocating|realigned)"
_PASSIVE = r"(?:(?:is|are|was|were|has been|have been|had been|will be)\s+)"
# Where a destination ends: the purpose or timing of the move is not the destination's name.
_TAIL = re.compile(r"\s+(?:in order|to (?:better|more|align|reflect|focus)|as (?:it|they|a result|part of the)|which|that|"
                   r"effective|beginning|starting|during|because|for (?:all|the|each)|and (?:prior|historical|all)|"
                   r"with (?:prior|historical|all|the)|\(|in the (?:first|second|third|fourth))\b.*$", re.I)
_SHAPES = (
    # "we moved our Advertising Cloud offerings from our Digital Experience segment into our Publishing and Advertising
    # segment"; "moving a titanium alloy location from Engine Products to Engineered Structures"
    re.compile(rf"\b{_VERB}\s+(?P<x>.{{3,160}}?)\s+from\s+(?P<a>.{{2,160}}?)\s+(?:in)?to\s+(?P<b>[^,.;:]{{2,160}})", re.I),
    # "The Consumer Ecosystem offering moved from the Small Business segment into the Consumer Tax segment"; "Certain
    # activities were transferred from A to B"
    re.compile(rf"(?P<x>[^,;:]{{3,160}}?)\s+{_PASSIVE}?{_VERB}\s+from\s+(?P<a>.{{2,160}}?)\s+(?:in)?to\s+(?P<b>[^,.;:]{{2,160}})", re.I),
    # "past service pension ... plus related assets, previously reported in the Automotive segment, have been realigned to
    # Corporate Other"; "marine businesses previously included in A and B are now part of C"
    re.compile(r"(?P<x>[^;:]{3,200}?),?\s+(?:which\s+(?:was|were|had been)\s+)?previously\s+(?:included|reported|presented|"
               r"recorded)\s+(?:in|within|as part of|under)\s+(?P<a>[^;:]{2,200}?),?\s+(?:(?:is|are|was|were|have been|has been)"
               r"\s+(?:now\s+)?(?:realigned|reported|included|presented|moved|transferred|reclassified|part)\s*(?:to|in|within|"
               r"into|under|as part of|of)?|(?:is|are)\s+now\s+part\s+of|became\s+part\s+of)\s+(?P<b>[^,.;:]{2,160})", re.I),
    # "Investment Banking additionally includes the results from lending to corporate clients, ..., previously reported
    # in Investing & Lending"
    re.compile(r"(?P<b>[^,;:]{2,160}?)\s+(?:now|additionally)\s+includes?\s+(?P<x>.{3,300}?),?\s+(?:which\s+(?:was|were)\s+)?"
               r"previously\s+(?:included|reported|presented|recorded)\s+(?:in|within|as part of|under)\s+(?P<a>[^,.;:]{2,160})",
               re.I),
    # "Raytheon Missiles & Defense (RMD) (a former RTX business segment which became part of Raytheon as a result of ..."
    re.compile(r"(?P<xn>(?:(?:[A-Z][\w.'-]*|&)\s+)*[A-Z][\w.'-]*(?:\s*\([A-Z&]{2,8}\))?)\s*\((?:a|an)\s+(?:former|legacy)"
               r"[^)]{0,80}?\bbecame\s+part\s+of\s+(?P<b>[^,.;:)]{2,120})"),
    # "the financial results of Nest are reported in the Google segment"
    re.compile(r"(?P<x>[^,;:]{3,160}?)\s+(?:is|are|will be)\s+(?:now\s+)?(?:reported|included|presented)\s+(?:in|within|under|"
               r"as part of)\s+(?P<b>[^,.;:]{2,160}?\b(?:segments?|groups?|divisions?|category))\b", re.I),
)


@dataclass(frozen=True)
class Move:
    """A move an issuer sentence states: the moved business or activity (`subject`), where it was (`source`, may be
    empty) and where it went (`destination`), each as printed."""
    subject: str
    source: str
    destination: str

    def role(self, line: Line) -> str | None:
        """The line's part in the move: the moved subject, the source, the destination, or None (not named)."""
        in_x, in_a, in_b = (bool(line.found_in(part)) for part in (self.subject, self.source, self.destination))
        if in_x and not (in_a or in_b):
            return MOVED
        if in_a and not in_b:
            return SOURCE
        if in_b:
            return DESTINATION
        return None


def _clean(text: str) -> str:
    text = _TAIL.sub("", normalize(text)).strip(" ,")
    text = re.sub(r"^[\s•·*\-–]+", "", text)
    text = re.sub(r"^(?:Effective|In|During|Beginning|Starting|As of|On|Following)\b[^,]{0,80}(?:,\s*\d{4})?,\s*", "", text,
                  flags=re.I)
    text = re.sub(r"^(?:the\s+)?(?:Company|Group|Corporation|Firm)(?:'s|’s)\s+", "", text, flags=re.I)
    text = re.sub(rf"^(?:{_ARTICLE})+", "", text, flags=re.I)
    text = re.sub(r"^(?:Additionally|Also|Specifically|Consequently|Accordingly|In addition),?\s+", "", text, flags=re.I)
    text = re.sub(rf"^.*?\b(?:by|we|company|which)\s+(?={_VERB}\b)", "", text, flags=re.I)
    return text.strip(" ,")


def parse_move(text: str) -> Move | None:
    """The move a sentence states, by the first generic shape that holds; None when it states none."""
    folded = normalize(text)
    for shape in _SHAPES:
        match = shape.search(folded)
        if match is None:
            continue
        parts = match.groupdict()
        subject = parts["xn"].strip() if parts.get("xn") else _clean(parts.get("x") or "")
        subject = re.sub(rf"^.*?\b{_VERB}\s+", "", subject, flags=re.I) if re.search(rf"\b{_VERB}\b", subject, re.I) else subject
        move = Move(subject, _clean(parts.get("a") or ""), _clean(parts.get("b") or ""))
        if len(move.subject) >= 3 and move.destination:
            return move
    return None


def sides(move: Move) -> tuple[list[str], list[str]]:
    """The lines a move leaves and joins, each name as printed ("A and B reportable segments" is two lines)."""
    def split(text: str) -> list[str]:
        text = re.sub(r"\s+(?:reportable\s+|operating\s+)?segments?$", "", text, flags=re.I)
        parts = re.split(r",\s*(?:and\s+)?|\s+and\s+(?=[A-Z])", text) if re.search(r"\bsegments\b", f"{move.source} {move.destination}", re.I) \
            else [text]
        return [p.strip() for p in parts if len(p.strip()) >= 2]
    return split(move.source), split(move.destination)
