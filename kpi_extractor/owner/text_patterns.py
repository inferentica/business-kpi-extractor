"""Sentences read by their whole wording, for a text source with `patterns`.

A `phrase` finds a figure by the words standing just before it. Some sentences have none that stay: Packaging Corp's 10-Q
says "our domestic containerboard prices were 11.5% higher, while export prices were flat", its release gives the inventory
change from the prior quarter and from the year before in either order, its 10-K says "We operate ten mills"; Masco's bullets
word one growth figure four ways. Each pattern is one wording, a regular expression matched inside one sentence, whose
group `figure` is the figure as printed and whose group `direction` (with `direction_words`) is the word giving its sign.

A pattern may name the period being read: {quarter} (first ... fourth) and {fy}, {last_fy} (the year before), and
{prior_quarter} with {prior_fy} (the quarter before): "tons compared to the {quarter} quarter of {last_fy}". {period} is the
period's own title, a quarter's or a year's: McCormick's release prints one growth table under "Fourth Quarter 2025" and again
under "Fiscal Year 2025", so one rule reads both and one replay proves it.

A figure may be a word in two cases only: "flat" (or "in line", "matched", "unchanged") is a growth of zero where the source
reads directions, and "ten" is a count. A dash with its percent sign ("— %") is a printed zero percent. Every wording that
matches must give one figure, or nothing is read."""
from __future__ import annotations

import re
from collections.abc import Iterator

UP = re.compile(r"grew|grow|grown|increased?|increases|rose|up|growth|higher|above", re.I)
DOWN = re.compile(r"decreased?|decreases|declined?|declines|fell|down|lower|below", re.I)
FLAT = re.compile(r"flat|unchanged|in line|matched", re.I)
_EXACT_AFTER = re.compile(r"\s*\(?\s*-?\d")   # "flat (0.18%)": the figure is the number, not zero
_BULLET = re.compile(r"[•◦▪●○]")              # a release's bullets run on in one block, with no full stop between
_ORDINALS = ("first", "second", "third", "fourth")
_TOKEN = re.compile(r"\{(quarter|fy|last_fy|prior_quarter|prior_fy|period)\}")
_ZERO_PERCENT = re.compile(r"(?:0(?:\.0+)?|[–—-])\s*%")
_COUNTS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
           "eighteen nineteen twenty").split()


def pattern_problem(pattern: str) -> str | None:
    """Why a pattern cannot be used, or None."""
    try:
        groups = set(re.compile(_TOKEN.sub("x", pattern)).groupindex)
    except re.error as error:
        return f"the pattern {pattern!r} is no regular expression: {error}"
    if "figure" not in groups or groups - {"figure", "direction"}:
        return f"a pattern names the group `figure`, and `direction` where a word gives the sign: {pattern!r}"
    return None


def filled(patterns: list[str], period: tuple[str, str] | None) -> list[str] | None:
    """The patterns with the period's words in them; None where they name one that this period (or none) does not have."""
    named = {token for pattern in patterns for token in _TOKEN.findall(pattern)}
    if not named:
        return patterns
    if period is None or not str(period[0]).isdigit():
        return None
    year, quarter = int(period[0]), {"Q1": 0, "Q2": 1, "Q3": 2, "Q4": 3}.get(str(period[1]))
    words = {"fy": str(year), "last_fy": str(year - 1)}
    if period[1] == "FY":
        words["period"] = rf"(?:Full|Fiscal)[-\s]+Year\s+{year}"
    if quarter is not None:
        words |= {"period": rf"{_ORDINALS[quarter]}\s+Quarter\s+{year}",
                  "quarter": _ORDINALS[quarter], "prior_quarter": _ORDINALS[quarter - 1], "prior_fy": str(year - (quarter == 0))}
    return [_TOKEN.sub(lambda token: words[token.group(1)], p) for p in patterns] if named <= set(words) else None


def pattern_matches(patterns: list[str], text: str, sentence_end: re.Pattern) -> Iterator[tuple[re.Match, int, int]]:
    """(match, sentence start, sentence end) of every pattern in every sentence of the text. A match is
    made in its sentence alone, so `^` is the sentence's start; its positions are the sentence's."""
    compiled = [re.compile(pattern, re.I) for pattern in patterns]
    start = 0
    for cut in [*sorted([*sentence_end.finditer(text), *_BULLET.finditer(text)], key=lambda cut: cut.start()), None]:
        end = cut.start() if cut else len(text)
        for pattern in compiled:
            for match in pattern.finditer(text[start:end]):
                if match.group("figure"):
                    yield match, start, end
        start = cut.end() if cut else end


def prints_zero_percent(printed: str) -> bool:
    """Whether a figure is a zero percent the filing prints: "0%", "0.0 %", or a dash with its percent sign."""
    return bool(_ZERO_PERCENT.fullmatch(printed.strip()))


def figure_word(printed: str, after: str, *, growth: bool, count: bool, percent: bool = False) -> int | None:
    """What a figure printed without digits is: 0 for "flat" in a growth sentence or "— %" in a percent one, 10 for "ten" in
    a count; else None."""
    if percent and prints_zero_percent(printed) and not re.search(r"\d", printed):
        return 0
    if growth and FLAT.fullmatch(printed) and not _EXACT_AFTER.match(after):
        return 0
    return _COUNTS.index(printed.lower()) if count and printed.lower() in _COUNTS else None


def sign_of(match: re.Match) -> tuple[int, str] | None:
    """(1 or -1, the word) of the match's `direction`; None where it has none, or a word that is neither."""
    word = (match.groupdict().get("direction") or "").strip()
    if UP.fullmatch(word):
        return 1, word
    return (-1, word) if DOWN.fullmatch(word) else None
