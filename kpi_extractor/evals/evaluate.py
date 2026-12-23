"""Scores the extractor against hand-verified values (evals/golden.json) without writing anything to production.

The run goes through the real pipeline and the real AI (through the control plane, as an "eval" run), but company
state starts empty and every value stays in memory. Each golden value is matched by company, period, unit and label.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

from ..ops.cli import company_pool
from ..ops.control import ControlPlane, Reply
from .list_score import REMOVED, proposed_again, score_lists  # noqa: F401 - scorers, as evaluate's
from ..pipeline import SymbolPipeline, SymbolResult
from ..sources.sec import configure_identity

GOLDEN = Path("evals/golden.json")  # relative to the repository root, where the workflow runs
# The quick set: one company for each way the extractor reads, about 38% of the full set's cost (2026-11-09: ¥1.54 of
# ¥4.06) and 53 of its 92 values. Every one of the 18 golden runs with a miss (Nov 4-9) had one in these companies. A push
# runs it; the full set runs weekly and before a reader or prompt change is done. TSMC: a foreign filer's 6-K release
# and quarterly report, replays. ASML: a 20-F filer's charts read by OCR. JPMorgan and Morgan Stanley: banks' financial
# supplement tables (Morgan Stanley missed in 18 runs). Meta: an 8-K release's quoted figures. Nvidia: XBRL segments on a
# 52/53-week calendar. SpaceX: a recent listing's prospectus. Adobe: KPIs filled from XBRL tags. Alphabet and Apple:
# U.S. releases with segment tables. Brookfield Asset Management: a 40-F asset manager's fundraising quotes.
QUICK_SET = ("TSM", "ASML", "JPM", "MS", "META", "NVDA", "SPCX", "ADBE", "GOOGL", "AAPL", "BAM")


def fixed_list_row(spec: dict) -> dict:
    """A trial's saved list (trial.json "lists") as the stored row the KPI-list step reads."""
    return {"groups": spec.get("groups") or [], "names": spec.get("names") or {}, "version": int(spec.get("version") or 1),
            "source_accession": spec.get("sourceAccession") or spec.get("source_accession") or "fixed"}


class EvalControl:
    """The control plane for AI calls and run bookkeeping; storage and company state stay local."""

    def __init__(self, plane: ControlPlane, stored_lists: bool = False, fixed_lists: dict[str, dict] | None = None,
                 mode: str | None = None, state_provider=None):
        self.plane = plane
        # Where the company state comes from (evals/state_provider.py), independent of the mode: the control plane, or
        # a local D-2/rehearsal database as of a historical cutoff.
        from .state_provider import PlaneStateProvider
        self.state_provider = state_provider or PlaneStateProvider(plane)
        # Evaluation modes (owner, 2026-12-05), never combined: `reader` (stored lists, empty state: source-reading
        # accuracy), `cold` (no list, no owner mapping, no prior identity: onboarding from nothing), `warm` (the stored
        # list, the stored owner-decided state and curations: owner-built companies take their actual owner refresh).
        self.mode = mode or ("reader" if stored_lists else "cold")
        self.stored_lists = self.mode in ("reader", "warm")
        # A trial's KPI lists given whole (an earlier trial's): a rerun then measures the readers alone, never a list
        # Propose writes differently each time (Grifols' 11 KPIs one run, none the next).
        self.fixed_lists = fixed_lists or {}
        self.values: dict[str, list[dict]] = {}
        self.specs: dict[str, dict] = {}  # the list a run writes (fresh lists): scored against the owner's
        # Owner-built companies run here from an empty state: the owner refresh then has no owner-decided line and reads
        # nothing (GOOGL's five golden lines, Phase 3 finalization trace). Their misses are named, never silent.
        self.owner_built_empty: set[str] = set()
        self.state_meta: dict[str, dict] = {}

    @property
    def run_id(self):
        return self.plane.run_id

    def call(self, operation: str, **payload) -> dict:
        if operation == "symbol_state":
            # The registry's CIK, so the company opens from its archived filing list as in production.
            sym = payload.get("symbol")
            state = self.state_provider.state(sym) if sym is not None else self.plane.call(operation, **payload)
            if sym is not None:
                self.state_meta[sym] = {
                    "exact": state.get("exact"),
                    "limitations": list(state.get("limitations") or []),
                }
            cik = state.get("cik")
            if sym in self.fixed_lists:
                return {"spec": fixed_list_row(self.fixed_lists[sym]), "filings": [], "values": [], "cik": cik}
            if self.mode == "warm":
                # Maintenance: preserve filings, values, spec, curations, cik, and V2 exact/limitations/registry metadata
                # so owner-built companies run their actual owner refresh (NoAi unchanged) without discarding filings.
                out = {
                    "spec": state.get("spec"),
                    "curations": state.get("curations") or [],
                    "filings": state.get("filings") or [],
                    "values": state.get("values") or [],
                    "cik": cik,
                }
                for key in ("exact", "limitations", "registry", "missing_components", "capabilities_satisfied",
                            "classification_status", "market_cutoff", "system_as_of_feed_seq"):
                    if key in state:
                        out[key] = state[key]
                return out
            if self.stored_lists:
                # Production's KPI list and saved row choices, with every filing read fresh: the readers are scored
                # without paying for (or varying with) a newly written list.
                if (state.get("spec") or {}).get("model") == "owner":
                    self.owner_built_empty.add(sym)
                return {"spec": state.get("spec"), "curations": state.get("curations") or [], "filings": [], "values": [],
                        "cik": cik}
            return {"spec": None, "filings": [], "values": [], "cik": cik}
        if operation == "store_statements":
            return {}
        if operation == "store":
            self.values.setdefault(payload["symbol"], []).extend(payload.get("values") or [])
            if payload.get("spec"):
                self.specs[payload["symbol"]] = payload["spec"]
            return {}
        return self.plane.call(operation, **payload)

    def ai(self, symbol: str, purpose: str, *args, **kwargs) -> str:
        # A list fixed for the run (a trial's lists_from) stays as it came: its audit finds nothing to add or retire.
        # Before, the audit grew it (USB 24 to 32 KPIs), so a rerun read twice the releases and measured another list.
        if purpose == "maintain" and symbol in self.fixed_lists:
            return Reply("{}", None)
        return self.plane.ai(symbol, purpose, *args, **kwargs)

    def ocr(self, *args, **kwargs) -> dict:
        return self.plane.ocr(*args, **kwargs)


def _eval_mode() -> str:
    """Resolve and validate evaluation mode consistently across `evaluate_symbol` and `main`."""
    raw = os.environ.get("KPI_EVAL_MODE")
    if raw is not None and raw.strip() != "":
        mode = raw.strip()
    else:
        mode = "reader" if os.environ.get("KPI_EVAL_LISTS", "fresh") == "stored" else "cold"
    if mode not in ("cold", "reader", "warm"):
        raise ValueError(f"invalid KPI_EVAL_MODE {mode!r}; expected one of: cold, reader, warm")
    return mode


def _eval_cutoff(state_provider) -> date | None:
    """Historical cutoff passed as `today` into `SymbolPipeline` so warm/reader evals never leak `date.today()`."""
    cutoff = getattr(state_provider, "cutoff", None)
    if isinstance(cutoff, date):
        return cutoff
    raw = os.environ.get("KPI_EVAL_CUTOFF", "").strip()
    if not raw:
        return None
    return date.fromisoformat(raw[:10])


def separate_mode_summaries(report: dict, golden: list[dict], captured: dict[str, list[dict]],
                            owner_empty: set[str], mode: str) -> dict:
    """Keep warm (owner-built maintenance) and reader/cold denominators strictly separate (Audit Item 22)."""
    report["mode"] = mode
    report["ownerBuiltEmptyState"] = sorted(owner_empty)
    if mode == "reader" and owner_empty:
        non_owner_golden = [item for item in golden if item["symbol"] not in owner_empty]
        non_owner_score = score(non_owner_golden, captured)
        report["readerNonOwnerSummary"] = {k: v for k, v in non_owner_score.items() if k != "results"}
        owner_items = [item for item in report.get("results") or [] if item["symbol"] in owner_empty]
        report["ownerBuiltEmptySummary"] = {
            "companies": sorted(owner_empty),
            "total": len(owner_items),
            "missing": sum(1 for item in owner_items if item["outcome"] == "missing"),
        }
    return report


def evaluate_symbol(plane: ControlPlane, symbol: str, quarters: int) -> tuple[SymbolResult, list[dict], dict | None]:
    """One company in its own process; what it would have stored comes back with its result."""
    mode = _eval_mode()
    stored = mode in ("reader", "warm")
    from .state_provider import provider_from_env
    state_provider = provider_from_env(plane)
    cutoff = _eval_cutoff(state_provider)
    control = EvalControl(plane, stored_lists=stored, mode=mode, state_provider=state_provider)
    try:
        # In warm and reader modes nothing is forced; pass historical cutoff as `today` to prevent post-cutoff leakage.
        result = SymbolPipeline(control, symbol, quarters, not stored, today=cutoff,
                                log=lambda line: print(line, flush=True)).run()
    except Exception as error:  # noqa: BLE001
        result = SymbolResult(symbol, errors=[f"{type(error).__name__}: {error}"[:300]])
    meta = control.state_meta.get(symbol)
    if meta is not None:
        result.state_exact = meta.get("exact")  # type: ignore[attr-defined]
        result.state_limitations = list(meta.get("limitations") or [])  # type: ignore[attr-defined]
    elif result.errors:
        result.state_exact = False  # type: ignore[attr-defined]
        result.state_limitations = ["state_not_loaded: symbol errored before calling symbol_state"]  # type: ignore[attr-defined]
    if symbol in control.owner_built_empty:
        result.errors = [*result.errors, "owner_built_empty_state: an owner-built list run from an empty state reads nothing"]
    return result, control.values.get(symbol, []), control.specs.get(symbol)


def score(golden: list[dict], captured: dict[str, list[dict]]) -> dict:
    """Correct, wrong (found with another value) and missing, per golden value."""
    results = []
    for item in golden:
        pattern = re.compile(item["label"], re.I)
        group = re.compile(item["group"], re.I) if item.get("group") else None
        target = date.fromisoformat(item["period_end"])
        latest: dict[tuple, dict] = {}
        for value in captured.get(item["symbol"], []):
            latest[(value["group_key"], value["kpi_key"], value["fiscal_year"], value["fiscal_period"])] = value
        candidates = [
            value for value in latest.values()
            if value["unit"] == item["unit"] and value["validation_status"] == "verified"
            and abs((date.fromisoformat(value["period_end"]) - target).days) <= 7
            and value["fiscal_period"] == item.get("fiscal_period", value["fiscal_period"])
            and pattern.search(value["kpi_label"])
            and (group is None or group.search(value["group_label"]))
        ]
        retitled = None
        if group is not None and not candidates and not item.get("absent"):
            # A group is known by its lines as well as its title: a fresh list titles Morgan Stanley's investment banking
            # breakdown "Revenue by Product". The figure counts when its group holds every golden line of that group,
            # and the result names the title it came under (p4-stabletitles fixes titles themselves).
            siblings = [re.compile(other["label"], re.I) for other in golden if other["symbol"] == item["symbol"]
                        and other.get("group") == item["group"] and other["period_end"] == item["period_end"] and not other.get("absent")]
            if len(siblings) >= 2:
                def holds_all(value: dict) -> bool:
                    labels = [v["kpi_label"] for v in latest.values() if v["group_key"] == value["group_key"]
                              and v["fiscal_year"] == value["fiscal_year"] and v["fiscal_period"] == value["fiscal_period"]]
                    return all(any(sibling.search(label) for label in labels) for sibling in siblings)
                candidates = [value for value in latest.values()
                              if value["unit"] == item["unit"] and value["validation_status"] == "verified"
                              and abs((date.fromisoformat(value["period_end"]) - target).days) <= 7
                              and value["fiscal_period"] == item.get("fiscal_period", value["fiscal_period"])
                              and pattern.search(value["kpi_label"]) and holds_all(value)]
                retitled = sorted({value["group_label"] for value in candidates}) or None
        if item.get("absent"):
            # A figure that must not be served: rows a reading once produced that were wrong (a segment's old name
            # beside its new one, a segment taken for a line of a breakdown).
            results.append({**item, "outcome": "wrong" if candidates else "correct", "methods": sorted({str(v.get("method")) for v in candidates}),
                            "found": [f"{float(value['value']):,.6g} {value.get('currency') or ''}".strip() for value in candidates]})
            continue
        if "wrong_value" in item:
            # A figure an audit found wrong whose true value the filing never states for the quarter (Philips gives only
            # January to June): serving that wrong value again is wrong; any other value is not scored.
            bad = float(item["wrong_value"])
            again = [value for value in candidates if abs(float(value["value"]) - bad) <= max(abs(bad) * 1e-6, 1e-9)]
            results.append({**item, "outcome": "wrong" if again else "optional", "methods": sorted({str(v.get("method")) for v in again}),
                            "found": [f"{float(value['value']):,.6g} {value.get('currency') or ''}".strip() for value in candidates][:3]})
            continue
        expected = float(item["value"])
        tolerance = float(item.get("tolerance", 1e-6))
        # The whole observation must match: the number, and its currency where the golden value names one.
        if any(abs(float(value["value"]) - expected) <= max(abs(expected) * tolerance, 1e-9)
               and value.get("currency") == item.get("currency", value.get("currency")) for value in candidates):
            outcome = "correct"
        elif candidates:
            outcome = "wrong"
        else:
            outcome = "optional" if item.get("optional") else "missing"
        results.append({**item, "outcome": outcome, "methods": sorted({str(v.get("method")) for v in candidates}),
                        "found": [f"{float(value['value']):,.6g} {value.get('currency') or ''}".strip() for value in candidates][:3],
                        **({"retitled": retitled} if retitled else {})})
    counted = [result for result in results if result["outcome"] != "optional"]
    correct = sum(1 for result in counted if result["outcome"] == "correct")
    wrong = sum(1 for result in counted if result["outcome"] == "wrong")
    return {
        "correct": correct,
        "wrong": wrong,
        "missing": sum(1 for result in counted if result["outcome"] == "missing"),
        "total": len(counted),
        "accuracy": correct / (correct + wrong) if correct + wrong else 1.0,
        "recall": correct / len(counted) if counted else 1.0,
        # Right figures found under another group title: correct, and counted so unstable titles stay visible.
        "retitled": sum(1 for result in counted if result.get("retitled") and result["outcome"] == "correct"),
        "results": results,
    }


def quick_set(golden: list[dict]) -> list[dict]:
    """The golden values of the quick set's companies."""
    return [item for item in golden if item["symbol"] in QUICK_SET]


def expected_text(result: dict) -> str:
    return f"{result['value']:,}" if "value" in result else "not served"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--golden", default=str(GOLDEN))
    parser.add_argument("--quarters", type=int, default=6)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--quick", action="store_true", help="Score only the quick set's companies (QUICK_SET)")
    args = parser.parse_args(argv)
    configure_identity()
    golden = json.loads(Path(args.golden).read_text())
    if args.quick:
        golden = quick_set(golden)
    symbols = sorted({item["symbol"] for item in golden})
    plane = ControlPlane(os.environ["BUSINESS_KPI_WORKFLOW_URL"])
    mode = _eval_mode()
    from .state_provider import provider_from_env
    state_provider = provider_from_env(plane)
    started = plane.call("start", runId=None, triggerType="eval", symbols=symbols, quarters=args.quarters,
                         forceRefresh=(mode == "cold"))
    plane.run_id = started["runId"]
    with company_pool(max(1, min(args.workers, len(symbols)))) as pool:
        outcomes = list(pool.map(evaluate_symbol, [plane] * len(symbols), symbols, [args.quarters] * len(symbols)))
    results = [result for result, _values, _spec in outcomes]
    captured = {symbol: values for symbol, (_result, values, _spec) in zip(symbols, outcomes)}
    report = score(golden, captured)
    # Name the misses of owner-built companies evaluated from an empty state (their cause is the harness, not a reader).
    owner_empty = {result.symbol for result in results if any(str(e).startswith("owner_built_empty_state") for e in result.errors)}
    for item in report["results"]:
        if item["symbol"] in owner_empty and item["outcome"] == "missing":
            item["reason"] = "owner_built_empty_state"
    # One mode per run and per report: warm and reader/cold denominators are never blended (Audit Item 22).
    separate_mode_summaries(report, golden, captured, owner_empty, mode)
    exact_flags = [
        False if (getattr(r, "state_exact", None) is None and r.errors) else getattr(r, "state_exact", None)
        for r in results
    ]
    observed_exact = [flag for flag in exact_flags if flag is not None]
    report["stateExact"] = all(observed_exact) if observed_exact else None
    report["stateLimitations"] = {
        r.symbol: list(getattr(r, "state_limitations", []) or [])
        for r in results if getattr(r, "state_limitations", None)
    }
    fresh = {symbol: spec for symbol, (_result, _values, spec) in zip(symbols, outcomes) if spec}
    if fresh and mode == "cold":
        owner = {}
        for symbol in fresh:
            state = state_provider.state(symbol)
            spec = state.get("spec") or {}
            if spec.get("owner_edited_at"):
                owner[symbol] = {**spec, "values": state.get("values") or []}  # what the company still reports
        report["lists"] = score_lists(fresh, owner, captured)
        removed = json.loads(REMOVED.read_text()) if REMOVED.exists() else []
        report["lists"]["proposedAgain"] = proposed_again(fresh, owner, removed)
    report["aiCalls"] = sum(result.ai_calls for result in results)
    report["flashOnlyReads"] = sum(result.flash_only_reads for result in results)
    report["secondReads"] = sum(result.second_reads for result in results)
    report["cacheWaits"] = sum(result.cache_waits for result in results)
    report["secondReadReasons"] = {reason: sum(r.second_read_reasons.get(reason, 0) for r in results)
                                   for reason in sorted({k for r in results for k in r.second_read_reasons})}
    report["replayedReads"] = sum(result.replayed_reads for result in results)
    report["replayOutcomes"] = {why: sum(r.replay_outcomes.get(why, 0) for r in results)
                                for why in sorted({k for r in results for k in r.replay_outcomes})}
    report["errors"] = {result.symbol: result.errors[:5] for result in results if result.errors}
    # Kept with the run, so a score can be compared with any earlier one; the workflow's artifact expires in 30 days.
    plane.call("finish", summary={**{key: value for key, value in report.items() if key != "results"},
                                  "results": [{key: result.get(key) for key in ("symbol", "period_end", "label", "group", "outcome", "found", "methods")}
                                              for result in report["results"]]})
    lists = report.get("lists")
    non_owner = report.get("readerNonOwnerSummary")
    lines = [f"Golden set: {report['correct']}/{report['total']} correct, {report['wrong']} wrong, {report['missing']} missing "
             f"(accuracy {report['accuracy']:.1%}, recall {report['recall']:.1%}); AI calls {report['aiCalls']}"
             + (f"; {report['retitled']} right under another group title" if report.get("retitled") else ""),
             *([f"Reader non-owner summary (excluding owner-built empty state: {', '.join(report['ownerBuiltEmptyState'])}): "
                f"{non_owner['correct']}/{non_owner['total']} correct, {non_owner['wrong']} wrong, {non_owner['missing']} missing "
                f"(accuracy {non_owner['accuracy']:.1%}, recall {non_owner['recall']:.1%})"]
               if report.get("ownerBuiltEmptyState") and non_owner else []),
             *([f"Propose against {lists['companies']} hand-edited lists, one to one: precision {lists['precision']:.0%}, "
                f"recall {lists['recall']:.0%} of {lists['current']} lines still reported ({lists['history']} history lines apart); "
                f"groups the owner removed proposed again: {len(lists.get('proposedAgain') or [])}"
                + (f" ({'; '.join(lists['proposedAgain'][:5])})" if lists.get("proposedAgain") else "")]
               if lists and lists["companies"] else []),
             "", "| Company | Period | KPI | Expected | Found | Outcome |", "|---|---|---|---|---|---|"]
    for result in report["results"]:
        lines.append(f"| {result['symbol']} | {result['period_end']} | {result['label']} | {expected_text(result)} | "
                     f"{', '.join(result['found']) or '—'} | {result['outcome']} |")
    text = "\n".join(lines)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        Path(summary).write_text(text + "\n")
    Path("eval-results").mkdir(exist_ok=True)
    Path("eval-results/report.json").write_text(json.dumps({**report, "captured": captured, "freshLists": fresh}, default=str, indent=1))
    return 0 if report["wrong"] == 0 and report["missing"] == 0 else 1  # a required value not found fails the run


if __name__ == "__main__":
    sys.exit(main())
