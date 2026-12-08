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
from .contracts import FiscalWindow, TimestampValue, fiscal_period_of_date, fiscal_window_for, is_after_cutoff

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
_CUE = r"(?:effective|as\s+of|on|beginning(?:\s+in)?|starting(?:\s+in)?|from|in|during)"
_MONTH_NAMES = (r"(?:January|Jan\.?|February|Feb\.?|March|Mar\.?|April|Apr\.?|May|June|Jun\.?|July|Jul\.?|"
                r"August|Aug\.?|September|Sept?\.?|October|Oct\.?|November|Nov\.?|December|Dec\.?)")
_ENDED_CUE = r"(?:(?:fiscal\s+)?year\s+ended|(?:52|53)[-\s]weeks?\s+ended|(?:quarter|period)\s+ended|ended|ending)"
_DATE_MDY = re.compile(rf"(?P<cue>{_CUE}|{_ENDED_CUE})?\s*(?P<month>{_MONTH_NAMES})\s+(?P<day>\d{{1,2}}),?\s+(?P<year>(?:19|20)\d{{2}})\b", re.I)
_DATE_ISO = re.compile(rf"(?P<cue>{_CUE}|{_ENDED_CUE})?\s*\b(?P<iso>(?:19|20)\d{{2}}-\d{{2}}-\d{{2}})\b", re.I)
_QUARTER_EXPR = re.compile(
    rf"(?P<cue>{_CUE})?\s*(?:(?P<q>Q[1-4])[\s\-]*(?:of\s+)?(?:fiscal(?:\s+year)?\s+|FY)?(?P<y1>(?:19|20)\d{{2}})|"
    rf"(?:the\s+)?(?P<ord>first|1st|second|2nd|third|3rd|fourth|4th)\s+quarter\s+(?:of\s+)?(?:fiscal(?:\s+year)?\s+|FY)?(?P<y2>(?:19|20)\d{{2}})|"
    rf"(?:fiscal(?:\s+year)?\s+|FY)?(?P<y3>(?:19|20)\d{{2}})[\s\-]+(?P<q3>Q[1-4]))\b", re.I,
)
_FISCAL_YEAR = re.compile(rf"(?P<cue>{_CUE}|for)?\s*(?:fiscal(?:\s+year)?\s+|FY)\s*(?P<year>(?:19|20)\d{{2}})\b", re.I)
_STANDARD_CODE = re.compile(
    r"\b(?:ASU|ASC|FAS|SFAS|FIN|EITF|SOP|FSP|SAB|Topic|Rule|Section|Release)\s+(?:No\.?\s*)?(?:19|20)\d{2}(?:-\d+)?|"
    r"\bNo\.?\s*(?:19|20)\d{2}(?:-\d+)?|\b(?:19|20)\d{2}-\d{2}\b", re.I,
)
_BARE_YEAR = re.compile(rf"(?P<cue>{_CUE}|for)?\s*(?P<year>(?:19|20)\d{{2}})\b", re.I)
_BACKGROUND_CTX = re.compile(r"\b(?:comparative|recast|prior(?:\s+period|\s+year)?|historical(?:ly)?|previously|since|before|earlier)\b", re.I)
_COORD_PREV = re.compile(r"(?:19|20)\d{2}\s*(?:,|and|or|to|through|vs\.?|versus)\s*$", re.I)
_REL_QUARTER = re.compile(r"\b(?:(?:beginning|starting|effective|in|during)\s+(?:the\s+)?(?:this|current)\s+(?:fiscal\s+)?quarter|this\s+(?:fiscal\s+)?quarter|current\s+(?:fiscal\s+)?quarter)\b", re.I)
_REL_YEAR = re.compile(r"\b(?:(?:beginning|starting|effective|in|during)\s+(?:the\s+)?(?:this|current)\s+(?:fiscal\s+)?year|this\s+(?:fiscal\s+)?year|current\s+(?:fiscal\s+)?year|this\s+fiscal)\b", re.I)


@dataclass(frozen=True)
class TemporalBinding:
    """Result of resolving a passage's temporal anchor through the 5-tier hierarchy."""
    tier: int
    period: FiscalWindow | None
    date_value: date | None
    reason: str
    ambiguous: bool = False


def _calendar_params(question: Question | None, source: SourceText | None) -> tuple[str, int, bool]:
    meta = (source.meta or {}) if source else {}
    wins = [w for w in (
        getattr(question, "effective_period", None) if question else None,
        question.temporal.target_period if question and question.temporal else None,
        question.temporal.effective_period if question and question.temporal else None,
    ) if isinstance(w, FiscalWindow)]
    fye = ((source.fiscal_year_end if source else None) or (question.fiscal_year_end if question else None)
           or meta.get("fiscal_year_end") or next((w.fiscal_year_end for w in wins if w.fiscal_year_end), None) or "1231")
    offset = int(meta.get("year_offset") or next((w.year_offset for w in wins if w.year_offset), 0) or 0)
    w52 = bool(meta.get("is_52_53_week") or any(w.is_52_53_week for w in wins))
    return str(fye), offset, w52


def _window(spec: FiscalWindow | dict | str | None, fye: str, offset: int, w52: bool) -> FiscalWindow | None:
    return fiscal_window_for(spec, fye, year_offset=offset, is_52_53_week=w52)


def effective_cutoff_of(question: Question, cutoff: str | TimestampValue | None = None) -> TimestampValue | str | None:
    return cutoff or question.cutoff or (question.temporal.cutoff if question.temporal else None)


def target_period_of(question: Question, source: SourceText | None = None) -> FiscalWindow | None:
    fye, offset, w52 = _calendar_params(question, source)
    raw = (question.effective_period or question.period
           or (question.temporal.target_period if question.temporal else None)
           or (question.temporal.effective_period if question.temporal else None))
    return _window(raw, fye, offset, w52)


def eligible_sources(question: Question, cutoff: str | TimestampValue | None = None) -> dict[str, SourceText]:
    """Filter `question.sources` by `disclosed_at <= effective_cutoff` before resolution and proposals."""
    eff_cutoff = effective_cutoff_of(question, cutoff)
    if not eff_cutoff:
        return dict(question.sources)
    return {k: s for k, s in question.sources.items() if not (s.disclosed_at and is_after_cutoff(s.disclosed_at, eff_cutoff))}


def _date_to_period(day: date, cue: str, fye: str, offset: int, w52: bool, target: FiscalWindow | None) -> FiscalWindow:
    if cue and re.search(_ENDED_CUE, cue, re.I):
        try:
            fy_str, fp = fiscal_label(day, fye, annual=bool(re.search(r"year|52|53", cue, re.I)), year_offset=offset)
            return _window({"fiscal_year": fy_str, "fiscal_period": fp}, fye, offset, w52)  # type: ignore[return-value]
        except ValueError:
            pass
    if w52 and target and target.start_date and target.end_date and target.start_date <= day <= target.end_date:
        return _window({"fiscal_year": target.fiscal_year, "fiscal_period": target.fiscal_period}, fye, offset, w52)  # type: ignore[return-value]
    fy, fp = fiscal_period_of_date(day, fye, year_offset=offset)
    return _window({"fiscal_year": fy, "fiscal_period": fp}, fye, offset, w52)  # type: ignore[return-value]


def _extract_tier1(text: str, fye: str, offset: int, w52: bool, target: FiscalWindow | None) -> TemporalBinding | None:
    masked = list(text)
    candidates: list[tuple[bool, bool, FiscalWindow, date | None, str]] = []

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
        win = _date_to_period(day, cue, fye, offset, w52, target)
        candidates.append((has_cue(cue, start), is_bg(start, end), win, day, f"date {day.isoformat()}"))
        mask(start, end)

    for m in _DATE_MDY.finditer(text):
        mon, day_n, yr = _MONTHS.get(m["month"].rstrip(".").lower()), int(m["day"]), int(m["year"])
        if mon and 1 <= day_n <= calendar.monthrange(yr, mon)[1]:
            record_date(date(yr, mon, day_n), (m["cue"] or "").strip(), m.start(), m.end())
    for m in _DATE_ISO.finditer("".join(masked)):
        try:
            record_date(date.fromisoformat(m["iso"]), (m["cue"] or "").strip(), m.start(), m.end())
        except ValueError:
            pass
    for m in _QUARTER_EXPR.finditer("".join(masked)):
        q = (m["q"] or m["q3"] or _ORDINAL_Q[(m["ord"] or "").lower()]).upper()
        yr = int(m["y1"] or m["y2"] or m["y3"])
        if (win := _window({"fiscal_year": yr, "fiscal_period": q}, fye, offset, w52)) is not None:
            candidates.append((has_cue(m["cue"], m.start()), is_bg(m.start(), m.end()), win, None, f"explicit {yr} {q}"))
        mask(m.start(), m.end())
    for m in _STANDARD_CODE.finditer("".join(masked)):
        mask(m.start(), m.end())
    for pattern, label in ((_FISCAL_YEAR, "FY"), (_BARE_YEAR, "year ")):
        for m in pattern.finditer("".join(masked)):
            yr = int(m["year"])
            if (win := _window({"fiscal_year": yr, "fiscal_period": "FY"}, fye, offset, w52)) is not None:
                candidates.append((has_cue(m["cue"], m.start()), is_bg(m.start(), m.end()), win, None, f"explicit {label}{yr}"))
            mask(m.start(), m.end())
    if not candidates:
        return None
    non_bg = [c for c in candidates if not c[1]]
    if not non_bg and (_REL_QUARTER.search(text) or _REL_YEAR.search(text)):
        return None
    pool = [c for c in non_bg if c[0]] or non_bg or candidates
    keys = {(c[2].fiscal_year, c[2].fiscal_period) for c in pool}
    years = {c[2].fiscal_year for c in pool}
    if len(years) > 1 or (len(keys) > 1 and any(k[1] in _QUARTERS for k in keys)):
        return TemporalBinding(5, None, None, f"ambiguous: conflicting temporal references ({', '.join(map(str, sorted(years)))})", ambiguous=True)
    _, _, win, d, why = pool[0]
    return TemporalBinding(1, win, d, why)


def _resolve_relative(rel_annual: bool, source: SourceText | None, question: Question | None,
                      fye: str, offset: int, w52: bool) -> TemporalBinding | None:
    rp = (source.reporting_period if source else None) or (
        question.temporal.source_reporting_period if question and question.temporal else None
    )
    if rp is not None:
        if (win := _window(rp, fye, offset, w52)) is None:
            return None
        if rel_annual:
            return TemporalBinding(2, _window({"fiscal_year": win.fiscal_year, "fiscal_period": "FY"}, fye, offset, w52),
                                   None, "relative fiscal year from reporting_period")
        if win.fiscal_period not in _QUARTERS:
            return TemporalBinding(5, None, None, "ambiguous: relative quarter in annual reporting_period", ambiguous=True)
        return TemporalBinding(2, win, None, "relative quarter from reporting_period")
    if source and source.disclosed_at and (ts := TimestampValue.parse(source.disclosed_at)) is not None:
        q_end = nominal_quarter_end_before(ts.day, fye)
        fy_str, fp = fiscal_label(q_end, fye, annual=False, year_offset=offset)
        return TemporalBinding(2, _window({"fiscal_year": fy_str, "fiscal_period": "FY" if rel_annual else fp},
                                          fye, offset, w52), None, "relative period from disclosed_at")
    return None


def bind_passage_time(text: str, source: SourceText | None = None, question: Question | None = None,
                      passage: Passage | None = None) -> TemporalBinding:
    """Resolve a passage's temporal anchor through the 5-tier hierarchy without inheriting `source.reporting_period`."""
    fye, offset, w52 = _calendar_params(question, source)
    target = target_period_of(question, source) if question is not None else None
    if (t1 := _extract_tier1(text, fye, offset, w52, target)) is not None:
        return t1
    is_rel_q, is_rel_y = bool(_REL_QUARTER.search(text)), bool(_REL_YEAR.search(text))
    if is_rel_q or is_rel_y:
        if is_rel_q and is_rel_y:
            return TemporalBinding(5, None, None, "ambiguous: conflicting relative quarter and year", ambiguous=True)
        if (t2 := _resolve_relative(is_rel_y, source, question, fye, offset, w52)) is not None:
            return t2
    sec_period = (passage.referenced_period if passage else None) or ((source.meta or {}).get("section_period") if source else None)
    if sec_period is not None and (win := _window(sec_period, fye, offset, w52)) is not None:
        return TemporalBinding(3, win, None, "section/referenced period")
    if passage and passage.referenced_date and (ts := TimestampValue.parse(passage.referenced_date)) is not None:
        fy, fp = fiscal_period_of_date(ts.day, fye, year_offset=offset)
        return TemporalBinding(3, _window({"fiscal_year": fy, "fiscal_period": fp}, fye, offset, w52), ts.day, "passage referenced_date")
    ctx_period = (passage.locator or {}).get("context_period") if passage else None
    if ctx_period is not None and (win := _window(ctx_period, fye, offset, w52)) is not None:
        return TemporalBinding(4, win, None, "locator context_period")
    return TemporalBinding(5, None, None, "undated: no explicit or contextual temporal binding")


_SUBPERIODS = {
    "FY": frozenset({"Q1", "Q2", "Q3", "Q4", "H1", "H2", "9M", "FY"}),
    "H1": frozenset({"Q1", "Q2", "H1"}),
    "H2": frozenset({"Q3", "Q4", "H2"}),
    "9M": frozenset({"Q1", "Q2", "Q3", "9M"}),
}


def _periods_compatible(actual: FiscalWindow, target: FiscalWindow) -> bool:
    if actual.fiscal_year != target.fiscal_year:
        return False
    a, t = actual.fiscal_period, target.fiscal_period
    if a == t:
        return True
    if a == "FY" or t == "FY":
        return True
    if a in _SUBPERIODS and t in _SUBPERIODS[a]:
        return True
    if t in _SUBPERIODS and a in _SUBPERIODS[t]:
        return True
    return False


def _cmp_key(win: FiscalWindow) -> tuple[int, int]:
    return (win.fiscal_year, _PERIOD_RANK.get(win.fiscal_period, 0))


def _period_after(a: FiscalWindow, b: FiscalWindow) -> bool:
    if a.fiscal_year != b.fiscal_year:
        return a.fiscal_year > b.fiscal_year
    if a.fiscal_period == "FY" or b.fiscal_period == "FY":
        return False
    return _PERIOD_RANK.get(a.fiscal_period, 0) > _PERIOD_RANK.get(b.fiscal_period, 0)


def _period_before(a: FiscalWindow, b: FiscalWindow) -> bool:
    if a.fiscal_year != b.fiscal_year:
        return a.fiscal_year < b.fiscal_year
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
    if cutoff and source and source.disclosed_at and is_after_cutoff(source.disclosed_at, cutoff):
        return f"recast: {source.key} was disclosed {source.disclosed_at}, after cutoff {getattr(cutoff, 'raw', cutoff)}"
    tc = question.temporal
    obs = tc.observation_period if tc else None
    if obs is not None and tc is not None:
        if tc.recast_coverage_from and _cmp_key(obs) < _cmp_key(tc.recast_coverage_from):
            return f"recast: observation period {obs.fiscal_year} {obs.fiscal_period} precedes recast coverage"
        if tc.recast_coverage_to and _cmp_key(obs) > _cmp_key(tc.recast_coverage_to):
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
        if obs is None and not _periods_compatible(binding.period, target):
            return f"recast: dates itself to {binding.period.fiscal_year} {binding.period.fiscal_period}, not {target.fiscal_year}"
    return None


def temporal_problem(text: str, purpose: str, question: Question, source: SourceText | None = None,
                     passage: Passage | None = None, *, require_transition_binding: bool | None = None) -> str | None:
    """Purpose-aware temporal validation across all quotation purposes; returns a refusal reason or None."""
    target = target_period_of(question, source)
    binding = bind_passage_time(text, source, question, passage)
    if purpose == "recast":
        return _recast_problem(binding, target, question, source)
    if target is None or binding.ambiguous:
        return f"{purpose}: {binding.reason}" if binding.ambiguous else None
    if purpose in TRANSITION_PURPOSES:
        strict = _has_phase4_context(question, source, passage) if require_transition_binding is None else require_transition_binding
        if binding.period is None:
            return f"{purpose}: undated passage cannot bind to {target.fiscal_year} {target.fiscal_period}" if strict else None
    elif purpose == "old_definition" and binding.period is not None:
        if _period_after(binding.period, target):
            return f"old_definition: dates itself to {binding.period.fiscal_year}, after {target.fiscal_year}"
        fye, offset, w52 = _calendar_params(question, source)
        src_rp = _window(source.reporting_period, fye, offset, w52) if source and source.reporting_period else None
        if (src_rp is not None and _periods_compatible(binding.period, src_rp)) or binding.period.fiscal_year in (
            target.fiscal_year, target.fiscal_year - 1
        ):
            return None
        return f"old_definition: dates itself to {binding.period.fiscal_year}, incompatible with {target.fiscal_year}"
    if binding.period is not None and not _periods_compatible(binding.period, target):
        return (f"{purpose}: dates itself to {binding.period.fiscal_year} {binding.period.fiscal_period}, "
                f"not {target.fiscal_year} {target.fiscal_period}")
    return None


def wrong_period_years(text: str, period: dict | FiscalWindow | None) -> list[int]:
    """Years that conflict with `period` (exact fiscal year/quarter check, no ±1 tolerance)."""
    if (target := fiscal_window_for(period)) is None:
        return []
    binding = bind_passage_time(text)
    if binding.ambiguous:
        return sorted({int(y) for y in re.findall(r"\b(?:19|20)\d{2}\b", text)}) or [target.fiscal_year]
    return [binding.period.fiscal_year] if binding.period is not None and not _periods_compatible(binding.period, target) else []
