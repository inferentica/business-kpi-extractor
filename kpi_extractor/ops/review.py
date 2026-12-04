"""Delivers review candidates (Docling or recovery readings that are not verified) to Quotiva Review (Phase 2, P2-18).

A `ReviewCandidate` (quality/review_candidates.py) is a record for a reviewer to look at: its source crop, labels, period
header, printed unit and scale, raw amount, every reader's reading, why it was held and how it was read. This module shapes
it into the control plane's `review_candidates` operation and sends it: control.call("review_candidates", symbol=...,
candidates=[...]). The backend (quotiva-co/quotiva, docs/architecture/quotiva-v2-evidence.md section 8.6) stores each in the
review queue (business_kpi_hand_reads, kind candidate), once per candidate id, and Review reads it at
/internal/v1/review/companies/{ticker}/candidates. A candidate is never an observation, a publication request or a decision:
nothing here builds a `PublicationRequest`, stores a figure or decides anything.

Sending is switched off unless `REVIEW_CANDIDATES_ENABLED` is "true" or "1" in the runner's environment (the backend's
rule, business-kpi-workflow `reviewCandidatesEnabled`); it is never on in production. Before sending, a candidate the
backend would refuse is refused here: it is not published, its evidence is a partial page record that passes
`evidence_problem`, it carries nothing but the contract's fields, and no path to a file on this machine goes with it.
"""
from __future__ import annotations

import os
from collections.abc import Callable, Sequence

from ..evidence import evidence_problem
from ..quality.review_candidates import ReviewCandidate

FLAG = "REVIEW_CANDIDATES_ENABLED"
OPERATION = "review_candidates"
MAX_PER_CALL = 50       # the backend's bound on one call's candidates
FIELDS = frozenset({"candidate_id", "case", "published", "source", "row_label", "section", "column_header", "period_sought",
                    "unit_text", "scale_text", "raw_amount", "readings", "hold_reasons", "reviewer_checks", "provenance",
                    "evidence", "missing", "notes"})


class ReviewCandidateRefused(ValueError):
    """A candidate that must not be sent: the backend would refuse it."""


def review_enabled(env=None) -> bool:
    """The backend's rule (business-kpi-workflow `reviewCandidatesEnabled`): only "true" or "1" switch it on."""
    return (os.environ if env is None else env).get(FLAG) in ("true", "1")


def candidate_record(candidate: ReviewCandidate) -> dict:
    """The candidate as the control plane takes it: its own payload, without the path of a crop written on this machine."""
    record = candidate.payload()
    record["source"] = {**record["source"], "crop_png": None}
    problem = record_problem(record)
    if problem:
        raise ReviewCandidateRefused(f"{record.get('candidate_id')}: {problem}")
    return record


def record_problem(record: dict) -> str | None:
    """What the backend would refuse in a record, found before sending (the backend judges again: it is the authority)."""
    if set(record) - FIELDS:
        return f"unknown fields {sorted(set(record) - FIELDS)}"
    if record.get("published") is not False:
        return "a review candidate is never published"
    evidence = record.get("evidence") or {}
    if evidence.get("completeness") != "partial" or evidence.get("kind") != "page":
        return "a review candidate's evidence is a partial page record"
    problem = evidence_problem(evidence)
    if problem:
        return f"evidence: {problem}"
    return None


def review_payload(symbol: str, candidates: Sequence[ReviewCandidate]) -> list[dict]:
    """The keyword payloads of `ControlPlane.call("review_candidates", **payload)`, at most MAX_PER_CALL candidates each,
    which adds the operation and the run's ID. The symbol is a company of the run; the backend resolves its company from the
    run's lock."""
    records = [candidate_record(candidate) for candidate in candidates]
    return [{"symbol": symbol, "candidates": records[start:start + MAX_PER_CALL]} for start in range(0, len(records), MAX_PER_CALL)]


def submit_candidates(control, symbol: str, candidates: Sequence[ReviewCandidate], *, env=None,
                      log: Callable[[str], None] = print) -> dict:
    """Sends a company's candidates through the control plane when review candidates are switched on; otherwise nothing is
    sent. Returns {"status": "off" | "sent" | "empty", "stored", "replayed", "conflicts"}: `replayed` candidates were stored
    before (the same id), `conflicts` are ids stored before with other content (the first record stands)."""
    if not candidates:
        return {"status": "empty", "stored": 0, "replayed": 0, "conflicts": []}
    payloads = review_payload(symbol, candidates)        # refused before the flag: a bad candidate is a bug whether or not it is sent
    if not review_enabled(env):
        log(f"review candidates are off ({FLAG}): {len(candidates)} candidates for {symbol} not sent")
        return {"status": "off", "stored": 0, "replayed": 0, "conflicts": []}
    total = {"status": "sent", "stored": 0, "replayed": 0, "conflicts": []}
    for payload in payloads:
        result = control.call(OPERATION, **payload).get("result") or {}
        total["stored"] += int(result.get("stored", 0))
        total["replayed"] += int(result.get("replayed", 0))
        total["conflicts"] += list(result.get("conflicts") or [])
    return total
