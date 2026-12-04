"""A small local demonstration of the review handoff (P2-18): candidates for the diagnostic cases and two positive controls.

    python -m kpi_extractor.evals.review_demo --captures evals/docling_cells.captures.json --recorded evals/docling_cells.recorded.json \\
        --out review-candidates.json [--html review.html --sources "$QUOTIVA_SOURCES"] [--deliver]

For each case it builds the `ReviewCandidate` a reviewer would see: Docling's cell as partial page evidence, the other
readers' readings of the same cell (DeepSeek's layout reading and RapidOCR's words from the recorded run), the reasons the
figure is held under the cell-level verification (evals/docling_gates.py) and the source crop. Nothing is published, stored
or decided; the Phase 4 Review lifecycle is out of scope. The HTML page is a static view for the demonstration only.

`--deliver` sends each company's candidates through the control plane's `review_candidates` operation (ops/review.py) when
REVIEW_CANDIDATES_ENABLED is on, inside a GitHub Actions run that holds the company locks; `deliver` does the same through
any control plane object, which is how the end-to-end test hands the six cases to the backend. No new Docling run is made:
the candidates come from the committed capture and recorded run.
"""
from __future__ import annotations

from .local_paths import sources_dir

import argparse
import base64
import html
import io
import json
from pathlib import Path

from ..ops.review import review_enabled, submit_candidates
from ..quality.review_candidates import ReaderReading, ReviewCandidate, build_candidate
from ..readers.docling import cell_evidence, page_from_dict
from .docling_cells import _inside, case_for, load_fixtures
from .docling_gates import verdict
from .docling_replay import current_status, load_artifact, locate_deepseek_cell, replay_page, words_in

# The cases of the handoff and what each should show (docs/operations/quotiva-docling-handoff.md).
CASES = [
    ("Bradesco: unit read as RS Million", "BBD-003-tax-3Q25", "held until the unit printed on the same table is verified"),
    ("Bradesco: unit read as RS Million", "BBD-003-tax-3Q26", "held until the unit printed on the same table is verified"),
    ("ASE: digits disagree", "ASX-image015-opinc-ex-Q2", "held: 21,932,480 against 21,932,490, and the Q2 header is garbled"),
    ("ASE: digits disagree", "ASX-image015-nonop-Q3", "held: (431,762) against (411,762)"),
    ("Rio Tinto: garbled Q4 heading", "RIO-results024-hamersley-Q4", "Q4 held"),
    ("Rio Tinto: positive control", "RIO-results024-hamersley-Q3", "Q3 reads cleanly"),
    ("Ambev: merged cell", "ABEV-007-margin", "scalar rejected; both labels shown"),
    ("Ford: positive control", "F-2026002-blue-Q3", "repeated segment names and two-level headers read cleanly"),
    ("Ford: positive control", "F-2026002-modele-9M", "repeated segment names and two-level headers read cleanly"),
    ("TSMC: positive control", "TSM-presentatione004-rev-usd-3Q26", "two currencies kept apart"),
    ("TSMC: positive control", "TSM-presentatione004-rev-twd-3Q26", "two currencies kept apart"),
]


def _header_box(cells: list, cell: dict) -> list | None:
    heads = [c["bbox"] for c in cells if c["is_header"] and c["bbox"][0] <= cell["bbox"][2] and c["bbox"][2] >= cell["bbox"][0] and c["bbox"][3] <= cell["bbox"][1]]
    return [min(h[0] for h in heads), min(h[1] for h in heads), max(h[2] for h in heads), max(h[3] for h in heads)] if heads else None


def build(fixtures: dict, captures: dict, artifact: dict) -> list[dict]:
    return [item for item, _candidate in build_with_candidates(fixtures, captures, artifact)]


def build_with_candidates(fixtures: dict, captures: dict, artifact: dict) -> list[tuple[dict, ReviewCandidate]]:
    """Each diagnostic case's demonstration item and the `ReviewCandidate` it shows."""
    out = []
    by_id = {c["id"]: c for c in fixtures["cells"]}
    for title, cell_id, expectation in CASES:
        fixture = by_id[cell_id]
        exhibit = fixtures["exhibits"][fixture["exhibit"]]
        capture = captures[fixture["exhibit"]]
        replay = replay_page(artifact[fixture["exhibit"]], tuple(exhibit["pixels"]))
        cell = _inside(capture["cells"], *fixture["center"])
        deepseek = locate_deepseek_cell(replay.tables, fixture["row"], fixture["printed"])
        result = verdict(case_for(fixture, cell, capture, replay, deepseek))
        page = page_from_dict(capture)
        doc_cell = next(c for c in page.cells if list(c.bbox) == list(cell["bbox"]) and c.text == cell["text"])
        evidence = cell_evidence(page, doc_cell, accession=exhibit["accession"]).payload()
        readings = [ReaderReading("docling", "rapidocr", cell["text"]),
                    ReaderReading("rapidocr-x2", "rapidocr", words_in(replay.words, tuple(cell["bbox"]))),
                    ReaderReading("deepseek-layout", "deepseek", deepseek["text"] if deepseek else None)]
        status, why = current_status(replay, deepseek)
        candidate = build_candidate(case=f"{title} [{cell_id}]", evidence=evidence, readings=readings, hold_reasons=list(result.reasons),
                                    period_sought=fixture["period"], header_bbox=tuple(_header_box(capture["cells"], cell) or ()) or None,
                                    row_label=cell["row_label"], section=tuple(cell["section"]), missing=tuple(cell["missing"]),
                                    notes=(f"Current agreement check: {status}" + (f" ({why})" if why else ""), f"Expected handling: {expectation}",
                                           f"Printed (fixture transcription): {fixture['printed']}"))
        out.append(({"title": title, "cell": cell_id, "candidate": candidate.payload(), "verdict": {"verified": result.verified, "reasons": list(result.reasons)},
                     "current_agreement": status}, candidate))
    return out


def symbol_of(cell_id: str) -> str:
    """The ticker a case's exhibit is filed under: the exhibit's id begins with it (BBD-003, ABEV-007, F-2026002)."""
    return cell_id.split("-")[0]


def by_symbol(pairs: list[tuple[dict, ReviewCandidate]]) -> dict[str, list[ReviewCandidate]]:
    """The cases' candidates grouped by company, in case order: one control-plane call per company (its run locks it)."""
    grouped: dict[str, list[ReviewCandidate]] = {}
    for item, candidate in pairs:
        grouped.setdefault(symbol_of(item["cell"]), []).append(candidate)
    return grouped


def deliver_in_run(pairs: list[tuple[dict, ReviewCandidate]], plane, *, env=None, log=print) -> dict[str, dict]:
    """The authorized path: a manual run of this GitHub execution for the cases' companies, each company locked as the
    pipeline locks it (`symbol_state`) before its candidates are sent, then released, and the run finished. The backend
    refuses an evaluation run, so this is not started as one; a company another run holds is left for a later attempt."""
    symbols = sorted(by_symbol(pairs))
    if not review_enabled(env):                       # off: no run is started and nothing is locked
        return deliver(pairs, plane, env=env, log=log)
    plane.run_id = plane.call("start", runId=None, triggerType="manual", symbols=symbols, quarters=1, forceRefresh=False)["runId"]
    answers: dict[str, dict] = {}
    try:
        for symbol in symbols:
            if plane.call("symbol_state", symbol=symbol).get("locked"):
                answers[symbol] = {"status": "locked", "stored": 0, "replayed": 0, "conflicts": []}
                continue
            try:
                answers[symbol] = submit_candidates(plane, symbol, by_symbol(pairs)[symbol], env=env, log=log)
            finally:
                plane.call("release", symbol=symbol)
        plane.call("finish", summary={"reviewCandidates": {symbol: {k: v for k, v in a.items() if k != "conflicts"} for symbol, a in answers.items()}})
    except Exception as error:
        plane.call("fail", errorMessage=f"review candidates delivery failed: {error}"[:500])
        raise
    return answers


def deliver(pairs: list[tuple[dict, ReviewCandidate]], control, *, env=None, log=print) -> dict[str, dict]:
    """Each company's candidates through `control` (ops/review.py: sent only when REVIEW_CANDIDATES_ENABLED is on)."""
    return {symbol: submit_candidates(control, symbol, candidates, env=env, log=log) for symbol, candidates in by_symbol(pairs).items()}


def crop_png(image_bytes: bytes, region: dict, box: list, header: list | None = None) -> bytes:
    """The reviewer's crop of the original: the region around the cell, the cell outlined in red and its heading in blue."""
    from PIL import Image, ImageDraw

    picture = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    draw = ImageDraw.Draw(picture)
    draw.rectangle(box, outline=(220, 30, 30), width=2)
    if header:
        draw.rectangle(header, outline=(30, 80, 220), width=2)
    x0, y0 = int(region["x"]), int(region["y"])
    if header:
        y0 = min(y0, int(header[1]) - 8)
    out = io.BytesIO()
    picture.crop((x0, y0, int(region["x"] + region["width"]), int(max(region["y"] + region["height"], box[3] + 8)))).save(out, "PNG")
    return out.getvalue()


def write_html(items: list[dict], sources: dict[str, bytes], path: Path) -> None:
    rows = []
    for item in items:
        c = item["candidate"]
        src = c["source"]
        image = sources.get(src["image"])
        picture = ""
        if image:
            png = crop_png(image, src["region"], src["bbox"], src["header_bbox"])
            picture = f'<img src="data:image/png;base64,{base64.b64encode(png).decode()}" style="max-width:520px;border:1px solid #bbb">'
        readings = "".join(f"<tr><td>{html.escape(r['reader'])}</td><td>{html.escape(r['family'])}</td><td><code>{html.escape(str(r['text']))}</code></td></tr>" for r in c["readings"])
        reasons = "".join(f"<li>{html.escape(h['text'])}</li>" for h in c["hold_reasons"]) or "<li>No hold: passes the cell-level checks (positive control)</li>"
        rows.append(f"""<section style="border:1px solid #ccc;margin:14px;padding:10px;font:14px sans-serif"><h3>{html.escape(c['case'])}</h3>
<div style="display:flex;gap:18px"><div>{picture}</div><div>
<p><b>Row</b> {html.escape(c['row_label'])} {html.escape(' / '.join(c['section']))}<br><b>Period heading</b> {html.escape(' / '.join(c['column_header']) or '(not recovered)')} <i>(sought {html.escape(str(c['period_sought']))})</i><br>
<b>Unit text</b> {html.escape(str(c['unit_text']))}<br><b>Candidate amount</b> <code>{html.escape(c['raw_amount'])}</code></p>
<table border="1" cellpadding="3"><tr><th>Reader</th><th>OCR family</th><th>Reading</th></tr>{readings}</table>
<p><b>Why held</b></p><ul>{reasons}</ul><p><b>Reviewer checks</b> {html.escape(', '.join(c['reviewer_checks']) or 'none')}</p>
<p style="color:#666">document {src['document_sha256'][:12]}… {src['image'] or ''} bbox {src['bbox']} ({src['space']}, {src['origin']}); candidate {c['candidate_id']}; not published</p></div></div></section>""")
    path.write_text("<!doctype html><meta charset=utf-8><title>Docling review candidates</title><h2 style='font-family:sans-serif'>Review candidates (demonstration)</h2>" + "".join(rows))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--captures", required=True)
    parser.add_argument("--recorded", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--html")
    parser.add_argument("--sources", default=str(sources_dir()))
    parser.add_argument("--deliver", action="store_true", help="send the candidates through the control plane (BUSINESS_KPI_WORKFLOW_URL, in a run)")
    args = parser.parse_args(argv)
    fixtures = load_fixtures()
    pairs = build_with_candidates(fixtures, json.loads(Path(args.captures).read_text()), load_artifact(Path(args.recorded)))
    items = [item for item, _candidate in pairs]
    Path(args.out).write_text(json.dumps({"candidates": items}, indent=1, ensure_ascii=False))
    if args.html:
        from .docling_cells import fetch

        paths = fetch(list(fixtures["exhibits"]), Path(args.sources))
        write_html(items, {p.name: p.read_bytes() for p in paths.values()}, Path(args.html))
    if args.deliver:
        import os

        from ..ops.control import ControlPlane

        for symbol, answer in deliver_in_run(pairs, ControlPlane(os.environ["BUSINESS_KPI_WORKFLOW_URL"])).items():
            print(f"{symbol}: {answer}")
    for item in items:
        print(f"{item['candidate']['case']:70} {'held: ' + ', '.join(item['verdict']['reasons']) if item['verdict']['reasons'] else 'no hold'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
