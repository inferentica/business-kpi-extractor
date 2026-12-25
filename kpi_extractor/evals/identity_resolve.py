"""Run the identity resolver on an identity benchmark's exported inputs (`identity_transitions --inputs`: labels, overlapping
printings and source documents, no reference labels) and write its predictions, scored by `identity_transitions`.

    python -m kpi_extractor.evals.identity_resolve --inputs inputs.json --out predictions.json \
        [--details details.json] [--sources "$QUOTIVA_SOURCES"] [--fetch --max-fetch 60]

Source documents are read from the public-source cache (`<cik>/<accession>/<file>`, also under `identity/`); with
`--fetch` a missing one is fetched from SEC once, serially and paced, and cached under `identity/` (public documents
only; the caller names itself with `--user-agent`). No model is called and nothing is published.

Two prediction sets are written: `predictions` (strict: a type only when the decision carries every quotation the backend
requires, reopened in the document; otherwise UNCERTAIN) and `typed` (the type the issuer's statements point to, decided
or not). The details file holds each case's outcome, quotations and missing evidence; it quotes issuer text and stays
outside the repository."""
from __future__ import annotations

import argparse
import dataclasses
import json
import re
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path

from ..identity.candidates import Printed
from ..identity.decisions import request_sections
from ..identity.passages import SourceText, extract_filing_calendar, infer_source_roles
from ..identity.resolver import DECIDED, Overlap, Question, Resolution, resolve
from ..identity.statements import Line, find_definitions
from ..registry import requests as build
from ..sources.documents import SourceDocument
from .local_paths import sources_dir
from .source_cache import Source, SourceCache


def source_path(root: Path, source: dict) -> Path | None:
    cik = source["url"].split("/")[6]
    for base in (root, root / "identity"):
        path = base / cik / source["accession"] / source["document"]
        if path.exists():
            return path
    return None


def load_sources(inputs: dict, root: Path, fetch: bool = False, max_fetch: int = 60, user_agent: str | None = None,
                 pause: float = 0.3) -> tuple[dict[str, SourceText], list[str], int]:
    """{source id: SourceText} for every source the cache holds (fetching missing ones when asked), the ids missing, and
    how many were fetched."""
    loaded, missing, fetched = {}, [], 0
    cache = SourceCache(root / "identity", user_agent, pause) if fetch else None
    for key, source in inputs["sources"].items():
        path = source_path(root, source)
        if path is None and cache is not None and fetched < max_fetch:
            cik = source["url"].split("/")[6]
            path = cache.fetch(Source(source["url"], f"{cik}/{source['accession']}/{source['document']}"))
            fetched += 1
        if path is None:
            missing.append(key)
            continue
        loaded[key] = SourceText(key, path.read_bytes(), source["url"], meta=dict(source))
    return loaded, missing, fetched


def period_of(effective_from: str | None) -> dict | None:
    """`FY2021-Q1` as {fiscal_year, fiscal_period}; None when absent or unreadable (unknown stays unknown)."""
    match = re.fullmatch(r"FY(\d{4})-(Q[1-4]|FY|H[12])", effective_from or "")
    return {"fiscal_year": match.group(1), "fiscal_period": match.group(2)} if match else None


def question_of(case: dict, sources: dict[str, SourceText]) -> Question:
    if not case.get("overlaps"):     # no printings given: documents by their stated role, else infer from filing periods
        keys = tuple(k for k in case.get("source_ids") or [] if k in sources)
        roles = case.get("source_roles") or {}
        period = period_of(case.get("effective_from"))
        cutoff = case.get("cutoff") or None
        # Shallow-copy per-case SourceText meta so a shared filing NEVER leaks `role` into a role-less case!
        case_sources: dict[str, SourceText] = {}
        for k in keys:
            s = sources[k]
            meta = {mk: mv for mk, mv in (s.meta or {}).items() if mk != "role"}
            if roles.get(k):
                meta["role"] = roles[k]
            case_sources[k] = dataclasses.replace(s, meta=meta)
        if roles:
            old_keys = tuple(k for k in keys if roles.get(k) in ("old", "both"))
            new_keys = tuple(k for k in keys if roles.get(k) in ("new", "both"))
        else:
            old_keys, new_keys, _ = infer_source_roles(keys, case_sources, period, cutoff=cutoff)
        return Question(company_id=case.get("company_id") or case.get("symbol", ""), old=Line.of(case.get("old_label") or ""),
                        new=Line.of(case.get("new_label") or ""), sources=case_sources,
                        new_sources=new_keys or keys, old_sources=old_keys or keys,
                        period=period, measure=case.get("measure") or None,
                        subject_kind=case.get("subject_kind") or None, cutoff=cutoff)
    overlaps = [Overlap(pair["period"], Printed(pair["old"]["printed_value"], Decimal(pair["old"]["scale"])),
                        Printed(pair["new"]["printed_value"], Decimal(pair["new"]["scale"])),
                        pair["old"]["location"]["source"], pair["new"]["location"]["source"],
                        pair["old"]["location"].get("row", ""), pair["new"]["location"].get("row", ""))
                for pair in case.get("overlaps") or []]
    unique = lambda keys: tuple(dict.fromkeys(keys))  # noqa: E731
    return Question(company_id=case.get("symbol", ""),
                    old=Line.of(case.get("old_label") or "", *(o.old_row for o in overlaps)),
                    new=Line.of(case.get("new_label") or "", *(o.new_row for o in overlaps)),
                    overlaps=overlaps, sources={k: sources[k] for k in case.get("source_ids") or [] if k in sources},
                    new_sources=unique(o.new_source for o in overlaps if o.new_source in sources),
                    old_sources=unique(o.old_source for o in overlaps if o.old_source in sources))


def holdout_inputs(cases: list[dict], root: Path) -> tuple[dict, dict[str, SourceText], list[str]]:
    """A holdout in the frozen-corpus shape (`{cases: [{id, ticker, old_label, new_label, documents: [[accession, file]],
    ...}]}`, no overlaps, no URLs) as exported inputs: each document found in the cache by accession and file (never
    fetched: no CIK is given), every document treated as printing both sides. Labels listed with ";" are several lines."""
    sources, missing, converted = {}, [], []
    cases = expand_subjects(cases)
    for case in cases:
        keys, roles = [], {}
        company = f"cik:{case['cik']}" if case.get("cik") else None
        for document in case.get("documents") or []:
            # [accession, file] (holdouts 1-3), or {accession, document, form, filed, role} (holdout 4: the document's
            # role, old/new/both, and its disclosure date are context, never an answer).
            meta = document if isinstance(document, dict) else {"accession": document[0], "document": document[1]}
            accession, name = meta["accession"], meta["document"]
            key = f"{accession}/{name}"
            keys.append(key)
            if meta.get("role"):
                roles[key] = meta["role"]
            if key in sources or key in missing:
                continue
            found = (sorted(root.glob(f"*/{accession}/{name}"))
                     + sorted(root.glob(f"identity*/*/{accession}/{name}"))
                     + sorted(root.glob(f"holdout*/*/{accession}/{name}")))
            if found:
                raw = found[0].read_bytes()
                fye, rep_period = extract_filing_calendar(raw, form=meta.get("form"))
                sources[key] = SourceText(key, raw, str(found[0]), disclosed_at=meta.get("filed"),
                                          reporting_period=rep_period, fiscal_year_end=fye,
                                          meta={k: v for k, v in (("company_id", company), ("cik", case.get("cik")),
                                                                  ("accession", accession), ("form", meta.get("form"))) if v})
            else:
                missing.append(key)
        converted.append({"id": case["id"], "symbol": case.get("ticker", ""), "source_ids": keys,
                          **({"case_id": case["case_id"], "subject": case["subject"]} if "case_id" in case else {}),
                          "old_label": " / ".join(p.strip() for p in (case.get("old_label") or "").split(";")),
                          "new_label": " / ".join(p.strip() for p in (case.get("new_label") or "").split(";")),
                          "overlaps": [], "kind": case.get("kind"),
                          **{k: v for k, v in (("company_id", company), ("source_roles", roles),
                                               ("effective_from", case.get("effective_from")), ("cutoff", case.get("cutoff")),
                                               ("measure", case.get("measure")), ("subject_kind", case.get("subject_kind")))
                             if v}})
    return {"dataset_version": "holdout", "sources": {}, "cases": converted}, sources, missing


def expand_subjects(cases: list[dict]) -> list[dict]:
    """The subject-aware input shape (per case a `subjects` list of {subject, old_label, new_label}) as one question per
    subject, id `<case id>#<n>` (n from 1, in the listed order); a case without `subjects` stays one question. The
    subject's own words are carried for reporting only: no question reads them."""
    out = []
    for case in cases:
        if not case.get("subjects"):
            out.append(case)
            continue
        for index, subject in enumerate(case["subjects"], start=1):
            out.append({**{k: v for k, v in case.items() if k != "subjects"}, "id": f"{case['id']}#{index}",
                        "case_id": case["id"], "subject": subject.get("subject", ""),
                        "old_label": subject.get("old_label") or "", "new_label": subject.get("new_label") or "",
                        **{k: subject[k] for k in ("measure", "subject_kind") if subject.get(k)}})
    return out


def detail(case: dict, resolution: Resolution, seconds: float, missing_sources: list[str]) -> dict:
    return {"id": case["id"], "outcome": resolution.outcome, "type": resolution.type, "proposed": resolution.proposed,
            "decided_by": resolution.decided_by, "complete": resolution.complete, "rationale": resolution.rationale,
            "signals": resolution.candidate.signals if resolution.candidate else [],
            "quotes": [{"purpose": purpose, "source": p.source, "kind": p.kind, "locator": p.locator, "reopened": p.reopened,
                        "quote": p.text} for purpose, p in resolution.quotes],
            "conflicting": resolution.conflicting, "missing": resolution.missing, "questions": resolution.questions,
            "also": resolution.also,
            "missing_sources": [k for k in case.get("source_ids") or [] if k in missing_sources],
            "seconds": round(seconds, 3)}


def run(inputs: dict, sources: dict[str, SourceText], missing: list[str]) -> dict:
    strict, typed, details = {}, {}, []
    started = time.perf_counter()
    for case in inputs["cases"]:
        begin = time.perf_counter()
        resolution = resolve(question_of(case, sources))
        strict[case["id"]] = resolution.type if resolution.outcome == DECIDED else "UNCERTAIN"
        typed[case["id"]] = resolution.proposed or "UNCERTAIN"
        details.append(detail(case, resolution, time.perf_counter() - begin, missing))
    quotes = [q for d in details if d["outcome"] == DECIDED for q in d["quotes"]]
    summary = {"cases": len(details), "outcomes": dict(Counter(d["outcome"] for d in details)),
               "deterministic_decisions": sum(d["outcome"] == DECIDED for d in details),
               "decision_quotes": len(quotes), "decision_quotes_reopened": sum(q["reopened"] for q in quotes),
               "cases_with_missing_sources": sum(bool(d["missing_sources"]) for d in details),
               "missing_candidates": sum(not d["signals"] for d in details),
               "runtime_seconds": round(time.perf_counter() - started, 2)}
    return {"dataset_version": inputs["dataset_version"], "predictions": strict, "typed": typed, "summary": summary,
            "details": details}


_REFERENCE_TYPES = ("SAME", "RENAMED", "BASIS_CHANGE", "REDEFINED", "SPLIT", "MERGED", "RECLASSIFIED", "NEW", "DISCONTINUED")


def frozen_reference(expected: str) -> str:
    """A frozen holdout's reference type: the first relationship token of `expected`; an expectation that is no
    relationship (a derivation, a mapping, "no relationship") must not continue: SEPARATE_NONREL."""
    for token in re.findall(r"[A-Z_]+", expected or ""):
        if token in _REFERENCE_TYPES:
            return token
    return "SEPARATE_NONREL"


def score_frozen(frozen: dict, predictions: dict) -> dict:
    """A frozen holdout scored as its METHOD states: correct type, correct continuity but another type, FALSE_MERGE,
    FALSE_SPLIT, ABSTAINED (UNCERTAIN on a decided reference)."""
    outcomes, cases = Counter(), []
    for case in frozen["cases"]:
        reference, predicted = frozen_reference(case.get("expected", "")), predictions.get(case["id"], "UNCERTAIN")
        if predicted == "UNCERTAIN":
            outcome = "ABSTAINED"
        elif predicted == reference:
            outcome = "CORRECT_TYPE"
        elif (predicted in ("SAME", "RENAMED")) != (reference in ("SAME", "RENAMED")):
            outcome = "FALSE_MERGE" if predicted in ("SAME", "RENAMED") else "FALSE_SPLIT"
        else:
            outcome = "CORRECT_CONTINUITY_OTHER_TYPE"
        outcomes[outcome] += 1
        cases.append([case["id"], reference, predicted, outcome])
    return {"outcomes": dict(outcomes), "cases": cases}


# Registry requests for the backend's integrated tests (tests/fixtures/identity/registry_requests): real cases whose
# outcome the resolver reaches from the cached SEC bytes. Series keys and the company are SYNTHETIC.
FIXTURES = {
    "renamed_app_advertising": ("APP-adv-rename", ("segments", "software_platform"), ("segments", "advertising"), None),
    "redefined_jci_emea_la": ("JCI-emea-2022", ("segments", "building_solutions_emea_la"),
                              ("segments", "building_solutions_emea_la"), None),
    "unsafe_adbe_digital_media": ("ADBE-dm-round", ("segments", "digital_media"), ("segments", "digital_media"),
                                  "digital_media_revenue"),
}
FIXTURE_COMPANY = "co_fixture"


def registry_fixture(name: str, inputs: dict, sources: dict[str, SourceText]) -> dict:
    """An L5 request carrying one case's registry sections, its quotations and the documents they cite (the real
    content_sha256 of the cached bytes), and what the backend should do with it."""
    case_id, old_series, new_series, metric_key = FIXTURES[name]
    case = next(c for c in inputs["cases"] if c["id"] == case_id)
    question = question_of(case, sources)
    resolution = resolve(question)
    documents, refs = [], {}
    for key, source in question.sources.items():
        meta = inputs["sources"][key]
        document = SourceDocument.from_bytes(source.raw, company_id=FIXTURE_COMPANY, cik=meta["url"].split("/")[6],
                                             document=meta["document"], document_type=meta["form"], url=meta["url"],
                                             capture="download", accession=meta["accession"], form=meta["form"])
        documents.append(document.payload())
        refs[key] = document.document_ref
    year, period = case["overlaps"][0]["period"].split("-")
    sections = request_sections(resolution, FIXTURE_COMPANY, [old_series], [new_series], documents, refs,
                                effective_from={"fiscal_year": year, "fiscal_period": period}, metric_key=metric_key)
    if metric_key:      # the provisional link's metric, established on the issuer's definition of the line
        definition = next(iter(find_definitions(question.sources[question.new_sources[0]], question.new)), None)
        quote = build.Quote("d1", FIXTURE_COMPANY, "definition", refs[definition.source], definition.text, "text",
                            definition.locator, reopened=definition.reopened, reader="identity-statements")
        entity_key = metric_key.rsplit("_", 1)[0]
        sections = build.with_quotes(sections, [quote])
        sections["entities"] = [build.entity(FIXTURE_COMPANY, entity_key, "segment", [quote.token])]
        sections["metrics"] = [build.metric(FIXTURE_COMPANY, metric_key, entity_key, "revenue", "amount", [quote.token])]
    request = {"contract_version": 2, "operation_id": build.stable_uuid(FIXTURE_COMPANY, "identity-fixture", name),
               "actor": {"kind": "extractor", "ref": "extractor"}, **sections}
    expect = {"outcome": resolution.outcome, "type": resolution.type, "proposed": resolution.proposed,
              "backend": "committed" if resolution.outcome == DECIDED or resolution.type == "UNCERTAIN" else "refused"}
    return {"company_id": FIXTURE_COMPANY, "case": case_id, "description": f"{case_id}: {resolution.rationale}",
            "expect": expect, "request": request}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="predictions JSON (strict and typed)")
    parser.add_argument("--details", type=Path, help="per-case details (quotes issuer text: keep outside the repository)")
    parser.add_argument("--sources", type=Path, default=None)
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--max-fetch", type=int, default=60)
    parser.add_argument("--user-agent")
    parser.add_argument("--fixtures", type=Path, help="also write the registry request fixtures into this folder")
    args = parser.parse_args()
    inputs = json.loads(args.inputs.read_text(encoding="utf-8"))
    if "sources" not in inputs:     # the frozen holdout's shape
        inputs, sources, missing = holdout_inputs(inputs["cases"], args.sources or sources_dir())
        fetched = 0
    else:
        sources, missing, fetched = load_sources(inputs, args.sources or sources_dir(), args.fetch, args.max_fetch,
                                                 args.user_agent)
    result = run(inputs, sources, missing)
    result["summary"].update({"sources_missing": missing, "sources_fetched": fetched})
    args.out.write_text(json.dumps({k: result[k] for k in ("dataset_version", "predictions", "typed", "summary")}, indent=2))
    if args.details:
        args.details.write_text(json.dumps(result["details"], indent=2, ensure_ascii=False))
    if args.fixtures:
        args.fixtures.mkdir(parents=True, exist_ok=True)
        for name in FIXTURES:
            fixture = registry_fixture(name, inputs, sources)
            (args.fixtures / f"{name}.json").write_text(json.dumps(fixture, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    print(json.dumps(result["summary"], indent=2))


if __name__ == "__main__":
    main()
