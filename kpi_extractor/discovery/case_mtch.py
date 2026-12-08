"""MTCH cold transition (Phase 3 §14.1, P3-16), offline over public sources in the local cache.

Start: the predecessor-only structure the Q1 2026 Form 10-Q gives (tests/fixtures/discovery/mtch_pre_transition.json):
Tinder, Hinge, Evergreen & Emerging and MG Asia in four groups. No successor template is installed.
1. The Q2 2026 Form 10-Q (0000891103-26-000130) is refreshed and, independently, searched: the refresh reads the known
   lines; discovery finds Everyone Everywhere in each group (XBRL new members for segment revenue, operating income and
   Adjusted EBITDA; a new row of the Direct Revenue table for brand revenue, whose XBRL member kept the predecessor's
   name and is relabeled — that line is held, never continued), the ended predecessors, and the issuer's statements.
2. The discoveries are established through one L5 request: entities, metrics, definitions, links, candidates and their
   states, MERGED relationships from the combination statement and both definitions, and the observations (Q2 2026 and
   the recast Q2 2025 column). Payers and RPP are discovered as operating statistics and kept unsupported.
3. The Q3 2026 Form 10-Q (0000891103-26-000163) is refreshed with the established lines; its discoveries must not create
   a second identity.
Each step is scored against independent expectations (tests/fixtures/discovery/mtch_expected.json).
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from ..domain.fiscal import fiscal_label
from ..registry.requests import Quote
from ..registry.view import RegistryView
from .establish import Establisher, merged_relationship, printing_quote, view_after
from .model import Known, KnownLine, normalized
from .run import Filing, process_filing
from .sentences import definition_statements, quotes_of
from .tables import TableDiscovery

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "discovery"
CIK = "891103"


def fiscal(end: date, months: int) -> tuple[str, str]:
    return fiscal_label(end, "1231", annual=months == 12)


def filings(company_id: str) -> dict[str, Filing]:
    make = lambda acc, doc, end, accepted: Filing(company_id, CIK, acc, doc, "10-Q", "10-Q", end, accepted, fiscal)  # noqa: E731
    return {"q1": make("0000891103-26-000073", "mtch-20260331.htm", date(2026, 3, 31), "2026-05-05T22:24:57Z"),
            "q2": make("0000891103-26-000130", "mtch-20260630.htm", date(2026, 6, 30), "2026-08-05T11:07:49Z"),
            "q3": make("0000891103-26-000163", "mtch-20260930.htm", date(2026, 9, 30), "2026-11-02T22:55:20Z")}


def pre_state() -> tuple[dict, Known]:
    pre = json.loads((FIXTURES / "mtch_pre_transition.json").read_text())
    return pre, Known.from_sources(pre["lines"], pre["labels"], pre["tables"])


def _definition_quotes(filing: Filing, names: set[str], purpose: str, company_id: str) -> list[Quote]:
    statements = [s for s in definition_statements(filing.parsed) if normalized(s.new_name or "") in names]
    quotes = quotes_of(statements, filing.parsed, company_id, filing.registration.document_ref, filing.raw)
    return [Quote(**{**q.__dict__, "purpose": purpose}) for q in quotes]


def establish_q2(company_id: str = "co_fixture"):
    """Steps 1 and 2: the outcome of the Q2 filing and its establishment."""
    pre, known = pre_state()
    docs = filings(company_id)
    q1, q2 = docs["q1"], docs["q2"]
    outcome = process_filing(q2, known)
    statements = quotes_of(outcome.statements, q2.parsed, company_id, q2.registration.document_ref, q2.raw)
    combined = next((s for s in outcome.statements if s.purpose == "relationship" and s.new_name), None)
    successor = normalized(combined.new_name) if combined else None
    ended = {d.group_key: d.detail.get("ended") for d in outcome.discoveries
             if d.kind == "reporting_change" and d.signature.get("change") == "structure"}
    predecessor_names = {normalized(name) for g, lines in known.groups().items() for line in lines
                         if line.kpi_key in (ended.get(g) or []) or normalized(line.labels[0] if line.labels else "") in (ended.get(g) or [])
                         for name in line.labels}
    old = _definition_quotes(q1, predecessor_names, "old_definition", company_id)
    new = _definition_quotes(q2, {successor} if successor else set(), "new_definition", company_id)
    definition_quotes = {d.candidate_id: q for d in outcome.discoveries if (q := printing_quote(d, company_id))}
    establisher = Establisher(company_id, RegistryView(company_id), known)
    plans = establisher.plan(outcome.discoveries)
    relationships = []
    for plan in plans:
        if plan.state != "established" or normalized(plan.discovery.label) != successor:
            continue
        group = plan.series[0]
        gone = [line for line in known.groups().get(group, []) if line.kpi_key in (ended.get(group) or [])
                or (line.labels and normalized(line.labels[0]) in (ended.get(group) or []))]
        if len(gone) >= 2:
            relationships.append(merged_relationship(company_id, [(line.group_key, line.kpi_key) for line in gone], plan.series,
                                                     [q for q in statements if q.purpose in ("relationship", "basis")] + old + new,
                                                     {"fiscal_year": "2026", "fiscal_period": "Q2"}))
    documents = [q2.registration.payload(), q1.registration.payload()]
    result = establisher.establish(outcome.discoveries, run_id="p3-discovery-mtch", job="discover", filing=q2.accession,
                                   documents=documents, quotes=statements + old + new, definition_quotes=definition_quotes,
                                   relationships=relationships, filing_currencies={q2.accession: "USD"}, structure="recast_2026q2",
                                   effective_from={"fiscal_year": "2026", "fiscal_period": "Q2"})
    return pre, known, outcome, result


def successor_known(known: Known, result) -> Known:
    """The known structure after establishment: continuing lines, less the ended predecessors (and the relabeled member
    the refresh no longer continues), plus the established lines as their candidate mappings describe them."""
    ended = {(d.group_key, k) for p in result.plans for d in [p.discovery] if d.kind == "reporting_change"
             for k in (d.detail.get("ended") or []) + ([d.detail["kpi_key"]] if d.detail.get("kpi_key") else [])}
    from dataclasses import replace
    lines = [replace(line, retired=(line.group_key, line.kpi_key) in ended
                     or any(g == line.group_key and line.labels and normalized(line.labels[0]) == label for g, label in ended))
             for line in known.lines]
    for mapping in result.mappings:
        locator = mapping["locator"]
        section = next((l.section for l in known.lines if l.group_key == mapping["group_key"] and l.section), "")
        label = next(p.discovery.label for p in result.plans if p.series == (mapping["group_key"], mapping["kpi_key"]))
        if mapping["source_kind"] == "xbrl":
            lines.append(KnownLine(mapping["group_key"], mapping["kpi_key"], tuple(locator["concepts"]),
                                   tuple(sorted(locator["members"].items())), tuple(locator.get("ignore") or ()), label, section))
        else:
            lines.append(KnownLine(mapping["group_key"], mapping["kpi_key"], label=label, section=section))
    return Known(lines)


def refresh_q3(known_after: Known, view, company_id: str = "co_fixture"):
    """Step 3: the next filing refreshed with the established lines (XBRL lines by their facts, table lines by their
    rows), and its discoveries planned against the registry as it stands after step 2."""
    q3 = filings(company_id)["q3"]
    outcome = process_filing(q3, known_after)
    _found, carried = TableDiscovery(company_id, known_after, fiscal, q3.registration, q3.raw).discover(q3.parsed)
    table_read = {key: readings[0].value for key, readings in carried.items() if readings}
    plans = Establisher(company_id, view, known_after).plan(outcome.discoveries)
    return outcome, table_read, plans


def score(expected: list[dict], found: dict[tuple[str, str, str], object], resolved: set[tuple[str, str]],
          ready: set[tuple[str, str, str]], held: set[tuple[str, str]]) -> dict:
    """expected / found / resolved / verified / published-ready / held / missing / incorrect, over the full denominator
    (unsupported expectations included: they count as held when discovered and unsupported, else missing)."""
    out = {"expected": len(expected), "supported": sum(1 for e in expected if e["supported"]), "found": 0, "resolved": 0,
           "verified": 0, "published_ready": 0, "held": 0, "unsupported": 0, "missing": 0, "incorrect": 0, "rows": []}
    for item in expected:
        key = (item["group"], normalized(item["label"]), f"{item['fiscal_year']}-{item['fiscal_period']}")
        got = found.get(key)
        if not item["supported"]:
            state = "unsupported" if (item["group"], normalized(item["label"])) in held else "missing"
            out["unsupported" if state == "unsupported" else "missing"] += 1
            out["rows"].append({**item, "outcome": state})
            continue
        if got is None:
            state = "held" if (item["group"], normalized(item["label"])) in held else "missing"
            out[state] += 1
            out["rows"].append({**item, "outcome": state})
            continue
        out["found"] += 1
        if str(got) != str(item["value"]):
            out["incorrect"] += 1
            out["rows"].append({**item, "outcome": "incorrect", "got": str(got)})
            continue
        out["resolved"] += (item["group"], normalized(item["label"])) in resolved
        out["verified"] += 1
        out["published_ready"] += key in ready
        out["rows"].append({**item, "outcome": "verified" + (" (published-ready)" if key in ready else "")})
    return out


def run(company_id: str = "co_fixture") -> dict:
    """The whole acceptance: scores for Q2 (cold transition) and Q3 (subsequent refresh), the request and the plans."""
    pre, known, outcome, result = establish_q2(company_id)
    expected = json.loads((FIXTURES / "mtch_expected.json").read_text())
    label_of = {(line.group_key, line.kpi_key): line.labels[0] for line in known.lines if line.labels}
    found, resolved, ready, held = {}, set(), set(), set()
    for (group, kpi), value in outcome.refreshed.items():
        found[(group, normalized(label_of.get((group, kpi), kpi)), "2026-Q2")] = value
        resolved.add((group, normalized(label_of.get((group, kpi), kpi))))
    request = result.request or {}
    for observation in request.get("observations", []):
        label = normalized(observation.get("attributes", {}).get("kpi_label", ""))
        key = (observation["group_key"], label, f"{observation['fiscal_year']}-{observation['fiscal_period']}")
        found[key] = int(observation["value"]) if observation["value"].lstrip("-").isdigit() else observation["value"]
        ready.add(key)
    for plan in result.plans:
        d = plan.discovery
        if plan.state == "established":
            resolved.add((plan.series[0], normalized(d.label)))
        if plan.state in ("held", "unsupported") and d.kind != "reporting_change":
            held.add((d.signature.get("group", d.group_key).replace("table:", "").split("~")[0], normalized(d.label)))
    q2 = score(expected["q2_2026"], found, resolved, ready, held)
    view = view_after(RegistryView(company_id), request)
    after = successor_known(known, result)
    q3_outcome, table_read, q3_plans = refresh_q3(after, view, company_id)
    label_after = {(line.group_key, line.kpi_key): line.labels[0] for line in after.lines if line.labels}
    found3, resolved3 = {}, set()
    for (group, kpi), value in {**q3_outcome.refreshed, **table_read}.items():
        found3[(group, normalized(label_after.get((group, kpi), kpi)), "2026-Q3")] = value
        resolved3.add((group, normalized(label_after.get((group, kpi), kpi))))
    held3 = {(p.discovery.signature.get("group", p.discovery.group_key).replace("table:", "").split("~")[0], normalized(p.discovery.label))
             for p in q3_plans if p.state in ("held", "unsupported") and p.discovery.kind != "reporting_change"}
    q3 = score(expected["q3_2026"], found3, resolved3, set(), held3)
    new_identities_q3 = [p for p in q3_plans if p.state == "established"]
    return {"q2": q2, "q3": q3, "request": request, "plans": result.plans, "mappings": result.mappings,
            "problems": result.problems, "q3_plans": q3_plans, "q3_new_identities": len(new_identities_q3),
            "q2_outcome": outcome, "q3_outcome": q3_outcome}
