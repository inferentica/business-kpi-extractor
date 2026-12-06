"""The real registry request for a model-assisted identity decision, for the local publication boundary (closure
acceptance, owner 2026-12-06, requirement C).

Validation v2's layer C is the validator's own pre-publication check; whether the registry accepts a decision is decided
only by the backend's publication boundary. For each model-accepted decision the evaluation builds the request the
extractor would send (`identity.decisions.request_sections`, the same path as a deterministic decision, with the
question's documents registered as `source_documents`), and the backend's local test
`supabase/tests/database/l5/model_assisted_boundary_test.ts` publishes it through `publication.publish` on a disposable
local database. Nothing here sends anything; no production system is involved.

    python -m kpi_extractor.evals.identity_boundary --synthetic    # the committed contract fixture (SYNTHETIC)
    python -m kpi_extractor.evals.identity_boundary --run result.json --out requests.json   # an evaluation's decisions
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys

from ..identity.decisions import request_sections
from ..identity.passages import SourceText
from ..identity.resolver import DECIDED, Question, Resolution
from ..sources.documents import SourceDocument

_CROCKFORD = "0123456789abcdefghjkmnpqrstvwxyz"
GROUP = "segments"


def company_id_of(cik: str) -> str:
    """A stable registry company id (`co_` and ten Crockford base-32 characters) for an evaluation's CIK."""
    number = int(hashlib.sha256(f"identity-eval:cik:{cik}".encode()).hexdigest(), 16)
    return "co_" + "".join(_CROCKFORD[(number >> (5 * i)) & 31] for i in range(10))


def slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:60] or "line"


def _series(line) -> list[tuple[str, str]]:
    return [(GROUP, slug(part[0])) for part in (line.parts or ([(n,) for n in line.names[:1]])) if part and part[0]]


def registry_request(case_id: str, resolution: Resolution, question: Question, cik: str) -> dict:
    """The publication request a model-accepted decision makes: its documents, quotations and relationship."""
    company_id = company_id_of(cik)
    documents, refs = [], {}
    for key, source in question.sources.items():
        accession, _, name = key.partition("/")
        registration = SourceDocument.from_bytes(
            source.raw, company_id=company_id, cik=str(cik), document=name or key, document_type="filing_document",
            url=f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{name}", capture="download",
            accession=accession or None, form=(source.meta or {}).get("form"), disclosed_at=source.disclosed_at,
            disclosed_precision="date" if source.disclosed_at else "unknown",
            disclosed_basis="filing_date" if source.disclosed_at else "unknown")
        documents.append(registration.payload())
        refs[key] = registration.document_ref
    sections = request_sections(resolution, company_id, _series(question.old), _series(question.new), documents, refs,
                                effective_from=question.period)
    return {"contract_version": 2, "operation_id": f"model-boundary:{case_id}",
            "actor": {"kind": "extractor", "ref": "identity-model-eval"}, **sections}


def requests_of_run(result: dict) -> list[dict]:
    """The stored requests of an evaluation run's model-accepted decisions."""
    return [{"case": c["id"], "type": c["final"], "request": c["registry_request"]}
            for c in result["cases"] if c.get("registry_request") and c.get("final_by") == "model_assisted"]


def synthetic_cases() -> list[dict]:
    """SYNTHETIC model-accepted decisions (validation v2 with a scripted verifier), for the committed contract fixture."""
    from ..identity.proposals import parse_proposal
    from ..identity.statements import Line
    from ..identity.validation import VerifierAnswer, validate_v2

    def doc(key: str, day: str, role: str, *paragraphs: str) -> SourceText:
        body = "".join(f"<p>{p}</p>" for p in paragraphs)
        return SourceText(key, f"<html><body>{body}</body></html>".encode(), f"https://example.test/{key}", disclosed_at=day,
                          meta={"company_id": "co_fixture", "role": role, "form": "10-Q"})

    old_def = "The Widgets segment includes our widget hardware and repair services."
    new_def = "The Widgets segment includes our widget hardware, repair services and Gadgets accessories."
    folded = "Beginning this quarter, the Gadgets accessories business was folded into Widgets."
    old = doc("0000000000-25-000101/w-20250331.htm", "2025-05-01", "old", old_def)
    new = doc("0000000000-26-000102/w-20260331.htm", "2026-05-01", "new", folded, new_def)
    question = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {s.key: s for s in (old, new)},
                        (new.key,), (old.key,), measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                        cutoff="2026-06-30")
    proposal = parse_proposal({"proposal_id": "synthetic-boundary-1", "provenance": "synthetic", "type": "REDEFINED",
                               "quotations": [{"document": new.key, "text": folded, "purpose": "relationship"},
                                              {"document": old.key, "text": old_def, "purpose": "old_definition"},
                                              {"document": new.key, "text": new_def, "purpose": "new_definition"}]})

    class Yes:
        def verify(self, request):
            return VerifierAnswer("yes", request.passages[0].id, folded)

    resolution, _ = validate_v2(proposal, question, Yes())
    assert resolution.outcome == DECIDED, resolution.rationale
    return [{"case": "synthetic-redefined", "type": resolution.type,
             "request": registry_request("synthetic-redefined", resolution, question, "9999999")}]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--synthetic", action="store_true")
    group.add_argument("--run", help="an evaluation result (identity_model_eval --out)")
    parser.add_argument("--out", help="write here instead of stdout")
    args = parser.parse_args(argv)
    cases = synthetic_cases() if args.synthetic else requests_of_run(json.loads(open(args.run, encoding="utf-8").read()))
    text = json.dumps({"cases": cases}, indent=1, ensure_ascii=False) + "\n"
    (open(args.out, "w", encoding="utf-8").write(text) if args.out else sys.stdout.write(text))


if __name__ == "__main__":
    main()
