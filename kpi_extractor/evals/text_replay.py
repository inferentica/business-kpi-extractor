"""A real historical replay of an owner `text` source mapping (acceptance P2-08): one issuer's sentence read again by
`owner/text_source.py` from each original release, judged against readings verified by hand from those releases
(evals/text_replay_cases.json: public URLs, the bytes' SHA-256, the printed sentences, the verified figures).

Each quarter is reported as correct (the figure read equals the verified one exactly), incorrect (another figure read)
or unresolved (no figure read, with the reader's reason): a mapping that refuses nearly everything is no success, and
one wrong reading is a failure. The mapping is enabled only through `enable_text_source` after `replay_text_source`.

Negative cases, each a separate report line:
- real documents: two sentences matching a shorter phrase; the sentence's second figure (a year-over-year percent:
  another unit); a sentence that prints the prior-year figure too, read at the prior-year position; every expected
  reading paired with the previous quarter's release (a wrong-period figure);
- synthetic variants of one real release (marked `synthetic`, built here by replacing text in the parsed document):
  changed wording, a scale change ($ billion to $ million), a currency change ($ to €), the sentence gone and an
  unrelated sentence printing the same value, and the sentence's figure changed while another sentence prints the
  verified value. Equal numbers never select a figure: the reading follows the words, never the value.

Reads only the shared source cache ($QUOTIVA_SOURCES/<cik>/<accession>/<file>); fetches nothing.
`python -m kpi_extractor.evals.text_replay [--out report.json]`."""
from __future__ import annotations

from .local_paths import sources_dir

import argparse
import hashlib
import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from ..documents.document import Document, TextBlock, parse_document
from ..owner.sources import TextSource
from ..owner.text_source import TextMappingRefused, enable_text_source, read_text, replay_text_source
from ..owner.resolve import ONE

CASES = Path(__file__).resolve().parents[2] / "evals" / "text_replay_cases.json"
SOURCES = sources_dir()
CODE_VERSION = "acceptance"


def load_cases(path: Path = CASES) -> dict:
    return json.loads(path.read_text())


def cached_documents(cases: dict, root: Path = SOURCES) -> dict[str, tuple[bytes, Document]]:
    """Each quarter's release by accession, from the cache, only when its bytes are the recorded ones."""
    found = {}
    for quarter in cases["quarters"]:
        path = root / cases["issuer"]["cik"] / quarter["accession"] / quarter["url"].rsplit("/", 1)[1]
        if not path.exists():
            continue
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != quarter["sha256"]:
            continue
        found[quarter["accession"]] = (raw, parse_document(raw.decode("utf-8", errors="replace"), quarter["url"]))
    return found


def source_of(mapping: dict, **change) -> TextSource:
    return TextSource.model_validate({**mapping, **change})


def classify(document: Document | None, source: TextSource, expected: str) -> dict:
    got = read_text(document, source)
    if got.found.status != ONE:
        return {"outcome": "unresolved", "reason": got.found.reason}
    read = got.found.locator["value_text"]
    outcome = "correct" if got.exact == Decimal(expected) else "incorrect"
    return {"outcome": outcome, "read": read, "value": str(got.exact), "quote": got.found.locator["quote"]}


def _line(name: str, kind: str, source: TextSource, pairs: list[tuple[dict, Document | None]]) -> dict:
    """One case: each quarter classified, then the replay and whether the mapping could be enabled."""
    quarters = [{"quarter": f"{row['fiscal_period']} FY{row['fiscal_year']}",
                 **classify(document, source, row["expected_value"])} for row, document in pairs]
    history = [({**row, "value": row["expected_value"]}, document) for row, document in pairs]
    replay = replay_text_source(source, history, code_version=CODE_VERSION, at="2026-12-04")
    try:
        enable_text_source(source, replay)
        enabled, refusal = True, None
    except TextMappingRefused as error:
        enabled, refusal = False, str(error)
    counts = {outcome: sum(1 for q in quarters if q["outcome"] == outcome) for outcome in ("correct", "incorrect", "unresolved")}
    return {"case": name, "documents": kind, **counts, "replay": {"matched": replay.matched, "wrong": len(replay.wrong),
            "gaps": len(replay.gaps), "passed": replay.passed}, "enabled": enabled, "refusal": refusal, "quarters": quarters}


def _evidence(row: dict, held: tuple[bytes, Document] | None, source: TextSource, cik: str) -> str:
    """The completeness of the `text` evidence for the quarter's reading, reopened in the release's downloaded bytes."""
    from ..readers.text_evidence import text_evidence
    from ..sources.documents import SourceDocument
    if held is None:
        return "no document"
    raw, document = held
    got = read_text(document, source)
    if got.found.status != ONE:
        return "no reading"
    registered = SourceDocument.from_bytes(raw, company_id="co_fixture", cik=cik, accession=row["accession"],
                                           document=row["url"].rsplit("/", 1)[1], document_type="EX-99.1", form="8-K",
                                           url=row["url"], capture="download", disclosed_at=row.get("released") or None,
                                           disclosed_precision="date" if row.get("released") else "unknown",
                                           disclosed_basis="filing_date" if row.get("released") else "unknown")
    locator = got.found.locator
    evidence = text_evidence(document, locator["block"], locator["quote"], locator["value_text"], registered, raw)
    return evidence.completeness


def _variant(document: Document, old: str, new: str) -> Document:
    """The parsed release with `old` replaced by `new` in the one block holding it (a synthetic variant)."""
    blocks = {key: (TextBlock(block.id, block.text.replace(old, new)) if old in block.text else block)
              for key, block in document.blocks.items()}
    assert sum(old in block.text for block in document.blocks.values()) == 1, old
    return replace(document, blocks=blocks)


def run(cases: dict, documents: dict[str, tuple[bytes, Document]]) -> dict:
    mapping = cases["mapping"]
    pairs = [(row, documents.get(row["accession"], (None, None))[1]) for row in cases["quarters"]]
    main = source_of(mapping)
    lines = [_line("mapping as chosen", "real", main, pairs)]
    lines[0]["evidence"] = [_evidence(row, documents.get(row["accession"]), main, cases["issuer"]["cik"]) for row, _ in pairs]
    lines.append(_line("two matching sentences (shorter phrase also matches the 12-month sentence)", "real",
                       source_of(mapping, phrase=["subscription", "revenue", "backlog", "was"]), pairs))
    lines.append(_line("the sentence's second figure (a year-over-year percent)", "real", source_of(mapping, number=1), pairs))
    shifted = [(row, pairs[index - 1][1]) for index, (row, _document) in enumerate(pairs) if index > 0]
    lines.append(_line("wrong period: each quarter read from the previous quarter's release", "real", main, shifted))
    comparative = cases["comparative"]
    cash = [(row, documents.get(row["accession"], (None, None))[1]) for row in comparative["quarters"]]
    lines.append(_line("comparative sentence, current figure", "real", source_of(comparative["mapping"]), cash))
    lines.append(_line("comparative sentence read at the prior-year figure", "real", source_of(comparative["mapping"], number=1),
                       cash))
    newest_row, newest = pairs[-1]
    if newest is not None:
        printed = newest_row["printed"]
        sentence = newest_row["sentence"]
        variants = {
            "changed wording": _variant(newest, "Total subscription revenue backlog was", "Total subscription revenue backlog ended the quarter at"),
            "scale change ($ billion to $ million)": _variant(newest, printed, "$27,548 million"),
            "currency change ($ to €)": _variant(newest, printed, printed.replace("$", "€")),
            "sentence gone, an unrelated sentence prints the same value": _variant(
                newest, sentence, f"Remaining performance obligations were {printed}, increasing 6.1% year-over-year"),
            "figure changed, another sentence prints the verified value": _variant(
                newest, sentence, f"Total subscription revenue backlog was $27.600 billion. Contracted bookings were {printed}"),
        }
        for name, document in variants.items():
            lines.append(_line(name, "synthetic", main, [(newest_row, document)]))
    return {"issuer": cases["issuer"]["name"], "metric": cases["metric"]["label"], "quarters_cached": len(documents),
            "quarters_listed": len(cases["quarters"]), "cases": lines}


def summary_table(report: dict) -> str:
    rows = ["| case | documents | correct | incorrect | unresolved | replay passed | enabled |", "|---|---|---|---|---|---|---|"]
    rows += [f"| {c['case']} | {c['documents']} | {c['correct']} | {c['incorrect']} | {c['unresolved']} | "
             f"{c['replay']['passed']} | {c['enabled']} |" for c in report["cases"]]
    return "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--cases", type=Path, default=CASES)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    cases = load_cases(args.cases)
    report = run(cases, cached_documents(cases))
    print(summary_table(report))
    if args.out:
        args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
