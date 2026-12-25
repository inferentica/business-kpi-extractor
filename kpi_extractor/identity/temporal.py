"""Exact temporal evidence binding and cutoff enforcement (`P4-02`).

Implements `eligible_sources`, the 5-tier `bind_passage_time` hierarchy (never silently inheriting
`source.reporting_period`), and purpose-aware `temporal_problem` across all quotation purposes.
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

from ..domain.fiscal import fiscal_label, nominal_quarter_end_before
from ..domain.periods import parse_fiscal_year_parts, period_containment, period_overlap_state, window_applies_to_period
from .contracts import (ELIGIBLE, INELIGIBLE, UNKNOWN, FiscalWindow, TimestampValue, disclosure_eligibility,
                        fiscal_period_of_date, fiscal_window_for)

if TYPE_CHECKING:
    from .passages import Passage, SourceText
    from .resolver import Question

TRANSITION_PURPOSES = frozenset({"relationship", "scope", "basis", "reclassification", "split", "merger"})
DEFINITION_PURPOSES = frozenset({"old_definition", "new_definition", "definition"})
_QUARTERS = frozenset({"Q1", "Q2", "Q3", "Q4"})
_PERIOD_RANK = {"Q1": 1, "Q2": 2, "H1": 2, "Q3": 3, "9M": 3, "Q4": 4, "H2": 4, "FY": 5}
_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4,
    "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8, "september": 9,
    "sep": 9, "sept": 9, "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}
_ORDINAL_Q = {"first": "Q1", "1st": "Q1", "second": "Q2", "2nd": "Q2", "third": "Q3", "3rd": "Q3", "fourth": "Q4", "4th": "Q4"}
_CUE = r"(?:effective(?:\s+in)?|as\s+of|on|beginning(?:\s+in)?|starting(?:\s+in)?|from|in|during)"
_MONTH_NAMES = (r"(?:January|Jan\.?|February|Feb\.?|March|Mar\.?|April|Apr\.?|May|June|Jun\.?|July|Jul\.?|"
                r"August|Aug\.?|September|Sept?\.?|October|Oct\.?|November|Nov\.?|December|Dec\.?)")
_ENDED_CUE = r"(?:(?:fiscal\s+)?year\s+ended|(?:52|53)[-\s]weeks?\s+ended|(?:quarter|period)\s+ended|ended|ending)"
_QUARTER_OF_FY_END = re.compile(
    rf"(?P<cue>{_CUE})?\s*(?:the\s+)?(?P<ord>first|1st|second|2nd|third|3rd|fourth|4th)\s+quarter\s+(?:of\s+)?"
    rf"(?:our\s+|the\s+)?(?:fiscal\s+year|year)\s+ended\s+(?P<month>{_MONTH_NAMES})\s+(?P<day>\d{{1,2}}),?\s+(?P<year>(?:19|20)\d{{2}})\b",
    re.I,
)
_DATE_MDY = re.compile(rf"(?P<cue>{_CUE}|{_ENDED_CUE})?\s*(?P<month>{_MONTH_NAMES})\s+(?P<day>\d{{1,2}}),?\s+(?P<year>(?:19|20)\d{{2}})\b", re.I)
_DATE_MY = re.compile(rf"(?P<cue>{_CUE}|{_ENDED_CUE})?\s*(?P<month>{_MONTH_NAMES})\s+(?P<year>(?:19|20)\d{{2}})\b", re.I)
_DATE_ISO = re.compile(rf"(?P<cue>{_CUE}|{_ENDED_CUE})?\s*\b(?P<iso>(?:19|20)\d{{2}}-\d{{2}}-\d{{2}})\b", re.I)
_QUARTER_EXPR = re.compile(
    rf"(?P<cue>{_CUE})?\s*(?:(?P<q>Q[1-4])[\s\-]*(?:of\s+)?(?:fiscal(?:\s+year)?\s+|FY)?(?P<y1>(?:19|20)\d{{2}})|"
    rf"(?P<qs>Q[1-4])\s*(?:['’]|FY)(?P<y2s>\d{{2}})|"
    rf"(?:the\s+)?(?P<ord>first|1st|second|2nd|third|3rd|fourth|4th)\s+quarter\s+(?:of\s+)?(?:fiscal(?:\s+year)?\s+|FY)?(?P<y2>(?:19|20)\d{{2}})|"
    rf"(?:fiscal(?:\s+year)?\s+|FY)?(?P<y3>(?:19|20)\d{{2}})[\s\-]+(?P<q3>Q[1-4]))\b", re.I,
)
_FISCAL_YEAR = re.compile(rf"(?P<cue>{_CUE}|for)?\s*(?:fiscal(?:\s+year)?\s+|FY)\s*(?P<year>(?:19|20)\d{{2}})\b", re.I)
_START_FY_CUE = re.compile(r"\b(?:beginning|starting|effective)\b", re.I)
_STANDARD_CODE = re.compile(
    r"\b(?:ASU|ASC|FAS|SFAS|FIN|EITF|SOP|FSP|SAB|Topic|Rule|Section|Release)\s+(?:No\.?\s*)?(?:19|20)\d{2}(?:-\d+)?|"
    r"\bNo\.?\s*(?:19|20)\d{2}(?:-\d+)?|\b(?:19|20)\d{2}-\d{2}\b", re.I,
)
_BARE_YEAR = re.compile(rf"(?P<cue>{_CUE}|for)?\s*(?P<year>(?:19|20)\d{{2}})\b", re.I)
_BACKGROUND_CTX = re.compile(r"\b(?:comparative|recast|prior(?:\s+period|\s+year)?|historical(?:ly)?|previously|since|before|earlier|divest(?:ed|iture)|acquir(?:ed|ing)|sold)\b", re.I)
_COORD_PREV = re.compile(r"(?:19|20)\d{2}\s*(?:,|and|or|to|through|vs\.?|versus)\s*$", re.I)
_REL_QUARTER = re.compile(r"\b(?:(?:beginning|starting|effective|in|during)\s+(?:the\s+)?(?:this|current)\s+(?:fiscal\s+)?quarter|this\s+(?:fiscal\s+)?quarter|current\s+(?:fiscal\s+)?quarter)\b", re.I)
_REL_YEAR = re.compile(r"\b(?:(?:beginning|starting|effective|in|during)\s+(?:the\s+)?(?:this|current)\s+(?:fiscal\s+)?year|this\s+(?:fiscal\s+)?year|current\s+(?:fiscal\s+)?year|this\s+fiscal)\b", re.I)
_PARA_LINK = re.compile(
    r"^(?:\W*)(?:(?:as\s+a\s+result|as\s+part)\s+of\b|"
    r"(?:in\s+connection|in\s+conjunction)\s+with\b|"
    r"(?:this|these|that|such|the)\s+(?:\w+\s+){0,2}?(?:changes?|realignments?|reorganizations?|reorganisations?|"
    r"integrations?|mergers?|separations?|divestitures?|transactions?|segment\s+changes?)\b|"
    r"following\s+(?:the|this)\b|accordingly\b|consequently\b|subsequently\b|upon\s+(?:closing|completion)\b|"
    r"prior\s+to\s+(?:the|this)\s+(?:reorganization|realignment|merger|separation|divestiture|integration)\b)",
    re.I,
)
_CARVEOUT_UNCHANGED = re.compile(
    r"^(?:\W*)(?:the|our)\s+[\w\s&'-]{1,40}\bsegments?\s+(?:remains?|remained)\s+(?:otherwise\s+)?unchanged\.?$",
    re.I,
)
_REORG_INTRO = re.compile(r"\b(?:reorganiz\w*|realign\w*)\b.{0,80}\bsegments?\b|\bsegments?\b.{0,80}\b(?:reorganiz\w*|realign\w*)\b", re.I)
_TRANSITION_INTRO = re.compile(
    r"\b(?:reorganiz\w*|realign\w*|integrat\w*|divest\w*|separat\w*|spin-?off|spun-?off|"
    r"merg\w*|renam\w*|changed\s+the\s+name|sold|eliminat\w*|ceased(?:\s+business)?\s+operations?|"
    r"discontinu\w*|shut\s*down|segment\s+(?:structure|reporting|changes?|performance|profit|income|measure)|"
    r"measure\s+of\s+segment|performance\s+measure|significant\s+segment\s+expense|"
    r"CODM|chief\s+operating\s+decision\s+maker|reportable\s+segments?)\b",
    re.I,
)


@dataclass(frozen=True)
class TemporalBinding:
    """Result of resolving a passage's temporal anchor through the 5-tier hierarchy."""
    tier: int
    period: FiscalWindow | None
    date_value: date | None
    reason: str
    ambiguous: bool = False


def _parse_own_ends(raw: object) -> tuple[date, ...]:
    if not raw or not isinstance(raw, (list, tuple)):
        return ()
    out: list[date] = []
    for item in raw:
        if isinstance(item, date):
            out.append(item)
        elif isinstance(item, str):
            try:
                out.append(date.fromisoformat(item[:10]))
            except ValueError:
                pass
    return tuple(out)


def _calendar_params(question: Question | None, source: SourceText | None) -> tuple[str | None, int, bool, tuple[date, ...]]:
    meta = (source.meta or {}) if source else {}
    wins = [w for w in (
        question.temporal.target_period if question and question.temporal else None,
        getattr(question, "effective_period", None) if question else None,
        question.temporal.effective_period if question and question.temporal else None,
    ) if isinstance(w, FiscalWindow)]
    fye = ((source.fiscal_year_end if source else None) or (question.fiscal_year_end if question else None)
           or meta.get("fiscal_year_end") or next((w.fiscal_year_end for w in wins if w.fiscal_year_end), None))
    offset = int(meta.get("year_offset") or next((w.year_offset for w in wins if w.year_offset), 0) or 0)
    w52 = bool(meta.get("is_52_53_week") or any(w.is_52_53_week for w in wins))
    own_ends = _parse_own_ends(meta.get("own_ends"))
    return (str(fye) if fye else None), offset, w52, own_ends


def _window(spec: FiscalWindow | dict | str | None, fye: str | None, offset: int, w52: bool,
            own_ends: tuple[date, ...] = ()) -> FiscalWindow | None:
    return fiscal_window_for(spec, fye, year_offset=offset, is_52_53_week=w52, own_ends=own_ends)


def _stricter_cutoff(a: TimestampValue | str, b: TimestampValue | str) -> TimestampValue | str:
    """Return the stricter (earlier or more precise on same day) cutoff; preserve unparseable/naive values to fail closed."""
    try:
        pa = TimestampValue.parse(a)
    except ValueError:
        return a
    try:
        pb = TimestampValue.parse(b)
    except ValueError:
        return b
    if pa is None or pa.precision == "naive_datetime":
        return a
    if pb is None or pb.precision == "naive_datetime":
        return b
    if pa.precision == "datetime" and pb.precision == "datetime":
        return a if pa.instant <= pb.instant else b  # type: ignore[operator]
    if pa.day != pb.day:
        return a if pa.day < pb.day else b
    # Same calendar day, mixed precision: intraday datetime is strictly tighter than end-of-day date-only.
    return a if pa.precision == "datetime" else b


def effective_cutoff_of(question: Question, cutoff: str | TimestampValue | None = None) -> TimestampValue | str | None:
    """Resolve the strictest applicable cutoff; explicit arguments can tighten but never silently widen question cutoff."""
    candidates = [c for c in (cutoff, question.cutoff, question.temporal.cutoff if question.temporal else None) if c is not None]
    if not candidates:
        return None
    best = candidates[0]
    for other in candidates[1:]:
        best = _stricter_cutoff(best, other)
    return best


def target_period_of(question: Question, source: SourceText | None = None) -> FiscalWindow | None:
    """Resolve the target period with explicit TemporalContext.target_period taking precedence over legacy Question.period."""
    fye, offset, w52, own_ends = _calendar_params(question, source)
    raw = (
        (question.temporal.target_period if question.temporal else None)
        or question.effective_period
        or (question.temporal.effective_period if question.temporal else None)
        or question.period
    )
    return _window(raw, fye, offset, w52, own_ends)


def target_period_conflict(question: Question, source: SourceText | None = None) -> str | None:
    """Return a refusal reason when multiple target/effective period fields on Question disagree."""
    fye, offset, w52, own_ends = _calendar_params(question, source)
    named = [
        ("temporal.target_period", question.temporal.target_period if question.temporal else None),
        ("effective_period", question.effective_period),
        ("temporal.effective_period", question.temporal.effective_period if question.temporal else None),
        ("period", question.period),
    ]
    parsed = [(name, _window(val, fye, offset, w52, own_ends)) for name, val in named if val is not None]
    valid = [(name, w) for name, w in parsed if w is not None]
    if len(valid) < 2:
        return None
    first_name, first_win = valid[0]
    for other_name, other_win in valid[1:]:
        if first_win.fiscal_year != other_win.fiscal_year or first_win.fiscal_period != other_win.fiscal_period:
            return (f"conflicting target periods: {first_name}={first_win.fiscal_year} {first_win.fiscal_period} vs "
                    f"{other_name}={other_win.fiscal_year} {other_win.fiscal_period}")
    return None


def strict_context_problems(question: Question, cutoff: str | TimestampValue | None = None) -> list[str]:
    """Mandatory temporal context checks for strict Phase 4 evaluation (F1); never silently falls back to legacy mode."""
    problems: list[str] = []
    eff_cutoff = effective_cutoff_of(question, cutoff)
    if eff_cutoff is None:
        problems.append("strict: authoritative cutoff is required")
    else:
        try:
            ts = TimestampValue.parse(eff_cutoff)
        except ValueError:
            ts = None
        if ts is None or ts.precision == "naive_datetime":
            problems.append(f"strict: cutoff {eff_cutoff!r} is invalid or timezone-naive")
    if (conflict := target_period_conflict(question)) is not None:
        problems.append(f"strict: {conflict}")
    elif target_period_of(question) is None:
        problems.append("strict: target_period is required")
    return problems


def eligible_sources(question: Question, cutoff: str | TimestampValue | None = None, *,
                     strict: bool = False) -> dict[str, SourceText]:
    """Filter `question.sources` using 3-state `disclosure_eligibility` (C1, F1).
    - Under strict=True: missing or invalid cutoff fails closed (returns {}).
    - Under strict=False (explicit legacy compatibility): missing cutoff preserves sources; when cutoff is set,
      only ELIGIBLE sources are returned (both INELIGIBLE and UNKNOWN fail closed)."""
    eff_cutoff = effective_cutoff_of(question, cutoff)
    if eff_cutoff is None:
        return {} if strict else dict(question.sources)
    if strict:
        try:
            c_ts = TimestampValue.parse(eff_cutoff)
        except ValueError:
            return {}
        if c_ts is None or c_ts.precision == "naive_datetime":
            return {}
    out: dict[str, SourceText] = {}
    for k, s in question.sources.items():
        if disclosure_eligibility(s.disclosed_at, eff_cutoff) == ELIGIBLE:
            out[k] = s
    return out


def _date_to_period(day: date, cue: str, fye: str | None, offset: int, w52: bool, target: FiscalWindow | None,
                    own_ends: tuple[date, ...] = ()) -> FiscalWindow | None:
    if not fye:
        return None
    if cue and re.search(_ENDED_CUE, cue, re.I):
        try:
            fy_str, fp = fiscal_label(day, fye, annual=bool(re.search(r"year|52|53", cue, re.I)), year_offset=offset)
            return _window({"fiscal_year": fy_str, "fiscal_period": fp}, fye, offset, w52, own_ends)
        except ValueError:
            pass
    if w52 and target and target.start_date and target.end_date and target.start_date <= day <= target.end_date:
        return _window({"fiscal_year": target.fiscal_year, "fiscal_period": target.fiscal_period}, fye, offset, w52, own_ends)
    res = fiscal_period_of_date(day, fye, year_offset=offset, own_ends=own_ends)
    if res is None:
        return None
    fy, fp = res
    return _window({"fiscal_year": fy, "fiscal_period": fp}, fye, offset, w52, own_ends)


def _extract_tier1(text: str, fye: str | None, offset: int, w52: bool, target: FiscalWindow | None,
                   own_ends: tuple[date, ...] = ()) -> TemporalBinding | None:
    masked = list(text)
    candidates: list[tuple[bool, bool, FiscalWindow, date | None, str]] = []
    unresolved_dates: list[date] = []

    def mask(start: int, end: int) -> None:
        masked[start:end] = [" "] * (end - start)

    def is_bg(start: int, end: int) -> bool:
        lo = max([0, *[text.rfind(sep, 0, start) + 1 for sep in (",", ";", ".", "(", ")")]])
        hi_cuts = [text.find(sep, end) for sep in (",", ";", ".", "(", ")") if text.find(sep, end) != -1]
        hi = min(hi_cuts) if hi_cuts else len(text)
        return bool(_BACKGROUND_CTX.search(text[max(lo, start - 35):min(hi, end + 35)]))

    def has_cue(cue: str | None, start: int) -> bool:
        return bool(cue) or bool(_COORD_PREV.search(text[max(0, start - 30):start]))

    def record_date(day: date, cue: str, start: int, end: int) -> None:
        win = _date_to_period(day, cue, fye, offset, w52, target, own_ends)
        if win is not None:
            candidates.append((has_cue(cue, start), is_bg(start, end), win, day, f"date {day.isoformat()}"))
        else:
            unresolved_dates.append(day)
        mask(start, end)

    for m in _QUARTER_OF_FY_END.finditer(text):
        mon, day_n, yr = _MONTHS.get(m["month"].rstrip(".").lower()), int(m["day"]), int(m["year"])
        q = _ORDINAL_Q[(m["ord"] or "").lower()]
        if mon and 1 <= day_n <= calendar.monthrange(yr, mon)[1]:
            end_day = date(yr, mon, day_n)
            if not fye:
                unresolved_dates.append(end_day)
                mask(m.start(), m.end())
                continue
            try:
                fy_str, _ = fiscal_label(end_day, fye, annual=True, year_offset=offset)
            except ValueError:
                unresolved_dates.append(end_day)
                mask(m.start(), m.end())
                continue
            if (win := _window({"fiscal_year": fy_str, "fiscal_period": q}, fye, offset, w52, own_ends)) is not None:
                candidates.append((has_cue(m["cue"], m.start()), is_bg(m.start(), m.end()), win, None,
                                   f"explicit {fy_str} {q}"))
            mask(m.start(), m.end())
    for m in _DATE_MDY.finditer("".join(masked)):
        mon, day_n, yr = _MONTHS.get(m["month"].rstrip(".").lower()), int(m["day"]), int(m["year"])
        if mon and 1 <= day_n <= calendar.monthrange(yr, mon)[1]:
            record_date(date(yr, mon, day_n), (m["cue"] or "").strip(), m.start(), m.end())
    for m in _DATE_ISO.finditer("".join(masked)):
        try:
            record_date(date.fromisoformat(m["iso"]), (m["cue"] or "").strip(), m.start(), m.end())
        except ValueError:
            pass
    for m in _DATE_MY.finditer("".join(masked)):
        mon, yr = _MONTHS.get(m["month"].rstrip(".").lower()), int(m["year"])
        if mon and fye:
            d_first = date(yr, mon, 1)
            d_last = date(yr, mon, calendar.monthrange(yr, mon)[1])
            p_first = fiscal_period_of_date(d_first, fye, year_offset=offset, own_ends=own_ends)
            p_last = fiscal_period_of_date(d_last, fye, year_offset=offset, own_ends=own_ends)
            if p_first is not None and p_first == p_last:
                if (win := _window({"fiscal_year": p_first[0], "fiscal_period": p_first[1]}, fye, offset, w52, own_ends)) is not None:
                    candidates.append((has_cue(m["cue"], m.start()), is_bg(m.start(), m.end()), win, d_first,
                                       f"month {yr}-{mon:02d}"))
                    mask(m.start(), m.end())
    for m in _QUARTER_EXPR.finditer("".join(masked)):
        q = (m["q"] or m["qs"] or m["q3"] or _ORDINAL_Q[(m["ord"] or "").lower()]).upper()
        yr = int(m["y1"] or m["y2"] or m["y3"]) if (m["y1"] or m["y2"] or m["y3"]) else 2000 + int(m["y2s"])
        if (win := _window({"fiscal_year": yr, "fiscal_period": q}, fye, offset, w52, own_ends)) is not None:
            candidates.append((has_cue(m["cue"], m.start()), is_bg(m.start(), m.end()), win, None, f"explicit {yr} {q}"))
        mask(m.start(), m.end())
    for m in _STANDARD_CODE.finditer("".join(masked)):
        mask(m.start(), m.end())
    for pattern, label in ((_FISCAL_YEAR, "FY"), (_BARE_YEAR, "year ")):
        for m in pattern.finditer("".join(masked)):
            yr = int(m["year"])
            fp = "Q1" if (pattern is _FISCAL_YEAR and m["cue"] and _START_FY_CUE.search(m["cue"])) else "FY"
            if (win := _window({"fiscal_year": yr, "fiscal_period": fp}, fye, offset, w52, own_ends)) is not None:
                candidates.append((has_cue(m["cue"], m.start()), is_bg(m.start(), m.end()), win, None, f"explicit {label}{yr}"))
            mask(m.start(), m.end())
    if not candidates:
        if unresolved_dates:
            return TemporalBinding(5, None, unresolved_dates[0],
                                   f"unresolved: calendar date {unresolved_dates[0].isoformat()} requires explicit fiscal_year_end",
                                   ambiguous=True)
        return None
    non_bg = [c for c in candidates if not c[1]]
    if not non_bg and (_REL_QUARTER.search(text) or _REL_YEAR.search(text)):
        return None
    pool = [c for c in non_bg if c[0]] or non_bg or candidates
    keys = {(str(c[2].fiscal_year), c[2].fiscal_period) for c in pool}
    years = {str(c[2].fiscal_year) for c in pool}
    if len(years) > 1 or (len(keys) > 1 and any(k[1] in _QUARTERS for k in keys)):
        return TemporalBinding(5, None, None, f"ambiguous: conflicting temporal references ({', '.join(sorted(years))})", ambiguous=True)
    _, _, win, d, why = pool[0]
    return TemporalBinding(1, win, d, why)


def _resolve_relative(rel_annual: bool, source: SourceText | None, question: Question | None,
                      fye: str | None, offset: int, w52: bool, own_ends: tuple[date, ...] = ()) -> TemporalBinding | None:
    rp = (source.reporting_period if source else None) or (
        question.temporal.source_reporting_period if question and question.temporal else None
    )
    if rp is not None:
        if (win := _window(rp, fye, offset, w52, own_ends)) is None:
            return None
        if rel_annual:
            return TemporalBinding(2, _window({"fiscal_year": win.fiscal_year, "fiscal_period": "FY"}, fye, offset, w52, own_ends),
                                   None, "relative fiscal year from reporting_period")
        if win.fiscal_period not in _QUARTERS:
            return TemporalBinding(5, None, None, "ambiguous: relative quarter in annual reporting_period", ambiguous=True)
        return TemporalBinding(2, win, None, "relative quarter from reporting_period")
    if fye and source and source.disclosed_at and (ts := TimestampValue.parse(source.disclosed_at)) is not None:
        q_end = nominal_quarter_end_before(ts.day, fye, own_ends=own_ends)
        fy_str, fp = fiscal_label(q_end, fye, annual=False, year_offset=offset)
        return TemporalBinding(2, _window({"fiscal_year": fy_str, "fiscal_period": "FY" if rel_annual else fp},
                                          fye, offset, w52, own_ends), None, "relative period from disclosed_at")
    return None


def bind_passage_time(text: str, source: SourceText | None = None, question: Question | None = None,
                      passage: Passage | None = None) -> TemporalBinding:
    """Resolve a passage's temporal anchor through the 5-tier hierarchy without inheriting `source.reporting_period`."""
    fye, offset, w52, own_ends = _calendar_params(question, source)
    target = target_period_of(question, source) if question is not None else None
    if (t1 := _extract_tier1(text, fye, offset, w52, target, own_ends)) is not None:
        return t1
    is_rel_q, is_rel_y = bool(_REL_QUARTER.search(text)), bool(_REL_YEAR.search(text))
    if is_rel_q or is_rel_y:
        if is_rel_q and is_rel_y:
            return TemporalBinding(5, None, None, "ambiguous: conflicting relative quarter and year", ambiguous=True)
        if (t2 := _resolve_relative(is_rel_y, source, question, fye, offset, w52, own_ends)) is not None:
            return t2
    sec_period = (passage.referenced_period if passage else None) or ((source.meta or {}).get("section_period") if source else None)
    if sec_period is not None and (win := _window(sec_period, fye, offset, w52, own_ends)) is not None:
        return TemporalBinding(3, win, None, "section/referenced period")
    if passage and passage.referenced_date and (ts := TimestampValue.parse(passage.referenced_date)) is not None:
        if fye is None:
            return TemporalBinding(5, None, ts.day, "unresolved: referenced_date requires explicit fiscal_year_end", ambiguous=True)
        res = fiscal_period_of_date(ts.day, fye, year_offset=offset, own_ends=own_ends)
        if res is not None:
            fy, fp = res
            return TemporalBinding(3, _window({"fiscal_year": fy, "fiscal_period": fp}, fye, offset, w52, own_ends), ts.day, "passage referenced_date")
    ctx_period = (passage.locator or {}).get("context_period") if passage else None
    if ctx_period is not None and (win := _window(ctx_period, fye, offset, w52, own_ends)) is not None:
        return TemporalBinding(4, win, None, "locator context_period")
    if source is not None and passage is not None and passage.kind == "text" and passage.locator:
        from .passages import enclosing_temporal_context
        enclosing_sent, preceding = enclosing_temporal_context(source, passage.locator, text)
        if enclosing_sent:
            if (enc := _extract_tier1(enclosing_sent, fye, offset, w52, target, own_ends)) is not None:
                return enc
        if preceding and (_PARA_LINK.search(text) or _CARVEOUT_UNCHANGED.search(text.strip())):
            intro_pat = _REORG_INTRO if _CARVEOUT_UNCHANGED.search(text.strip()) and not _PARA_LINK.search(text) else _TRANSITION_INTRO
            prev_bindings = [b for s in reversed(preceding)
                             if intro_pat.search(s)
                             and (b := _extract_tier1(s, fye, offset, w52, target, own_ends)) is not None]
            if prev_bindings:
                if prev_bindings[0].ambiguous:
                    return prev_bindings[0]
                if prev_bindings[0].period is not None:
                    return TemporalBinding(3, prev_bindings[0].period, prev_bindings[0].date_value,
                                           f"enclosing paragraph ({prev_bindings[0].reason})")
    return TemporalBinding(5, None, None, "undated: no explicit or contextual temporal binding")


_SUBPERIODS = {
    "FY": frozenset({"Q1", "Q2", "Q3", "Q4", "H1", "H2", "9M", "FY"}),
    "H1": frozenset({"Q1", "Q2", "H1"}),
    "H2": frozenset({"Q3", "Q4", "H2"}),
    "9M": frozenset({"Q1", "Q2", "Q3", "9M"}),
}


def _periods_compatible(actual: FiscalWindow, target: FiscalWindow, *, purpose: str = "relationship") -> bool:
    """Directional, purpose-aware period compatibility aligned with `domain/periods.py`:
    - For transition purposes, coarser evidence (FY/H1/H2/9M) CANNOT establish a more precise target (Q1..Q4).
    - For definition/continuity/recast purposes, an enclosing period (e.g. FY definition for Q1) is compatible."""
    if actual.start_date is not None and actual.end_date is not None and target.start_date is not None and target.end_date is not None:
        fp_a, fp_t = actual.to_financial_period(), target.to_financial_period()
        if purpose in TRANSITION_PURPOSES:
            return period_containment(fp_t, fp_a) == "contains"
        return period_containment(fp_a, fp_t) == "contains" or period_containment(fp_t, fp_a) == "contains"
    if str(actual.fiscal_year) != str(target.fiscal_year):
        return False
    a, t = actual.fiscal_period, target.fiscal_period
    if a == t:
        return True
    if purpose in TRANSITION_PURPOSES:
        return t in _SUBPERIODS and a in _SUBPERIODS[t]
    if a in _SUBPERIODS and t in _SUBPERIODS[a]:
        return True
    if t in _SUBPERIODS and a in _SUBPERIODS[t]:
        return True
    return False


def _cmp_key(win: FiscalWindow) -> tuple[int, str, int]:
    year_num, suffix = parse_fiscal_year_parts(win.fiscal_year)
    return (year_num if year_num is not None else 0, suffix, _PERIOD_RANK.get(win.fiscal_period, 0))


def _prev_fiscal_year(fy: int | str) -> int | None:
    year_num, suffix = parse_fiscal_year_parts(fy)
    if year_num is None or suffix:
        return None
    return year_num - 1


def _period_after(a: FiscalWindow, b: FiscalWindow) -> bool:
    if a.start_date is not None and a.end_date is not None and b.start_date is not None and b.end_date is not None:
        if period_overlap_state(a.to_financial_period(), b.to_financial_period()) == "overlap":
            return False
        return a.start_date > b.end_date
    ya, sa = parse_fiscal_year_parts(a.fiscal_year)
    yb, sb = parse_fiscal_year_parts(b.fiscal_year)
    if (ya, sa) != (yb, sb):
        if sa or sb:
            return False
        return (ya or 0) > (yb or 0)
    if a.fiscal_period == "FY" or b.fiscal_period == "FY":
        return False
    return _PERIOD_RANK.get(a.fiscal_period, 0) > _PERIOD_RANK.get(b.fiscal_period, 0)


def _period_before(a: FiscalWindow, b: FiscalWindow) -> bool:
    if a.start_date is not None and a.end_date is not None and b.start_date is not None and b.end_date is not None:
        if period_overlap_state(a.to_financial_period(), b.to_financial_period()) == "overlap":
            return False
        return a.end_date < b.start_date
    ya, sa = parse_fiscal_year_parts(a.fiscal_year)
    yb, sb = parse_fiscal_year_parts(b.fiscal_year)
    if (ya, sa) != (yb, sb):
        if sa or sb:
            return False
        return (ya or 0) < (yb or 0)
    if a.fiscal_period == "FY" or b.fiscal_period == "FY":
        return False
    return _PERIOD_RANK.get(a.fiscal_period, 0) < _PERIOD_RANK.get(b.fiscal_period, 0)


def _has_phase4_context(question: Question, source: SourceText | None, passage: Passage | None) -> bool:
    return bool(
        question.effective_period is not None or question.temporal is not None or question.fiscal_year_end is not None
        or (source is not None and (source.reporting_period is not None or source.fiscal_year_end is not None))
        or (passage is not None and (passage.referenced_period is not None or passage.referenced_date is not None
                                      or passage.temporal_tier is not None))
    )


def _recast_problem(binding: TemporalBinding, target: FiscalWindow | None, question: Question,
                    source: SourceText | None) -> str | None:
    cutoff = effective_cutoff_of(question)
    if cutoff and source:
        status = disclosure_eligibility(source.disclosed_at, cutoff)
        if status == INELIGIBLE:
            return f"recast: {source.key} was disclosed {source.disclosed_at}, after cutoff {getattr(cutoff, 'raw', cutoff)}"
        if status == UNKNOWN:
            return f"recast: {source.key} disclosure eligibility is unknown ({source.disclosed_at!r} vs cutoff {getattr(cutoff, 'raw', cutoff)!r})"
    tc = question.temporal
    obs = tc.observation_period if tc else None
    if obs is not None and tc is not None:
        if tc.recast_coverage_from and not window_applies_to_period(
            tc.recast_coverage_from.to_financial_period(), None, obs.to_financial_period(), mode="exact_full"
        ):
            return f"recast: observation period {obs.fiscal_year} {obs.fiscal_period} precedes recast coverage"
        if tc.recast_coverage_to and not window_applies_to_period(
            None, tc.recast_coverage_to.to_financial_period(), obs.to_financial_period(), mode="exact_full"
        ):
            return f"recast: observation period {obs.fiscal_year} {obs.fiscal_period} exceeds recast coverage"
    if obs is not None and target is not None and _cmp_key(target) < _cmp_key(obs):
        return f"recast: transition period {target.fiscal_year} precedes observation period {obs.fiscal_year}"
    if binding.ambiguous:
        return f"recast: {binding.reason}"
    if binding.period is None and target is not None and _has_phase4_context(question, source, None):
        return f"recast: undated passage cannot establish recast coverage for {target.fiscal_year}"
    if binding.period is not None and target is not None:
        if obs is not None and (_period_before(binding.period, obs) or _period_after(binding.period, target)):
            return f"recast: passage period {binding.period.fiscal_year} is outside {obs.fiscal_year}..{target.fiscal_year}"
        if obs is None and not _periods_compatible(binding.period, target, purpose="recast"):
            return f"recast: dates itself to {binding.period.fiscal_year} {binding.period.fiscal_period}, not {target.fiscal_year}"
    return None


def temporal_problem(text: str, purpose: str, question: Question, source: SourceText | None = None,
                     passage: Passage | None = None, *, require_transition_binding: bool | None = None,
                     strict: bool = False) -> str | None:
    """Purpose-aware temporal validation across all quotation purposes; returns a refusal reason or None.
    Under strict=True, missing target_period and undated transition passages always fail closed (F1)."""
    if (conflict := target_period_conflict(question, source)) is not None:
        return f"{purpose}: {conflict}"
    target = target_period_of(question, source)
    binding = bind_passage_time(text, source, question, passage)
    if purpose == "recast":
        return _recast_problem(binding, target, question, source)
    if purpose in DEFINITION_PURPOSES and binding.ambiguous and _BACKGROUND_CTX.search(text):
        return None
    if binding.ambiguous:
        return f"{purpose}: {binding.reason}"
    if target is None:
        return f"{purpose}: target_period is required under strict temporal validation" if strict else None
    if purpose in TRANSITION_PURPOSES:
        need_binding = True if strict else (_has_phase4_context(question, source, passage) if require_transition_binding is None else require_transition_binding)
        if binding.period is None:
            return f"{purpose}: undated passage cannot bind to {target.fiscal_year} {target.fiscal_period}" if need_binding else None
    elif purpose == "old_definition" and binding.period is not None:
        if _period_after(binding.period, target):
            return f"old_definition: dates itself to {binding.period.fiscal_year}, after {target.fiscal_year}"
        fye, offset, w52, own_ends = _calendar_params(question, source)
        src_rp = _window(source.reporting_period, fye, offset, w52, own_ends) if source and source.reporting_period else None
        prev_year = _prev_fiscal_year(target.fiscal_year)
        if (src_rp is not None and _periods_compatible(binding.period, src_rp, purpose="old_definition")) or (
            str(binding.period.fiscal_year) == str(target.fiscal_year)
            or (prev_year is not None and binding.period.fiscal_year == prev_year)
        ):
            return None
        return f"old_definition: dates itself to {binding.period.fiscal_year}, incompatible with {target.fiscal_year}"
    if binding.period is not None and not _periods_compatible(binding.period, target, purpose=purpose):
        return (f"{purpose}: dates itself to {binding.period.fiscal_year} {binding.period.fiscal_period}, "
                f"not {target.fiscal_year} {target.fiscal_period}")
    return None


def wrong_period_years(text: str, period: dict | FiscalWindow | None) -> list[int | str]:
    """Years that conflict with `period` (exact fiscal year/quarter check, no ±1 tolerance)."""
    if (target := fiscal_window_for(period)) is None:
        return []
    binding = bind_passage_time(text)
    if binding.ambiguous:
        found_years = sorted(
            {int(y) if y.isdigit() else y for y in re.findall(r"\b(?:19|20)\d{2}T?\b", text)},
            key=lambda v: str(v),
        )
        return found_years or [target.fiscal_year]
    return [binding.period.fiscal_year] if binding.period is not None and not _periods_compatible(binding.period, target, purpose="relationship") else []
