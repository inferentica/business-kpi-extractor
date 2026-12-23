"""What makes an evidence record fail contract version 2, by the backend's rules (`publication.evidence_problem`).

Returns None for a valid record, else the first problem, worded as the backend words it. Structural only: whether the
document is registered with these bytes is the backend's check at publication; whether the printed text is really at
the locator is the reader's `verification`.
"""
from __future__ import annotations

import re
from datetime import date

_QNAME = re.compile(r"^[A-Za-z_][\w.-]*:[A-Za-z_][\w.-]*$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_DECIMALS = re.compile(r"^(-?[0-9]+|INF)$")
_CONFIG = re.compile(r"^sha256:[0-9a-f]{64}$")

REQUIRED = {
    "xbrl": ("concept", "dimensions", "period", "context_ref", "unit_ref", "unit", "decimals"),
    "table": ("table", "table_index", "heading", "section", "row_label", "row_index", "column_header", "column_index", "cell_text"),
    "text": ("block_id", "block_index", "block_sha256", "quote", "value_text", "value_offset", "unit_words"),
    "page": ("space", "page_size", "origin", "rotation", "bbox", "crop", "label", "column_header", "value_source", "readers"),
    "derivation": ("rule", "formula", "calc_version", "inputs", "basis_ref", "unit", "currency", "available_at", "rounding"),
}
OPTIONAL = {"xbrl": ("entity", "fact_id", "ix"), "table": ("spans", "unit_scope"), "text": (),
            "page": ("page", "image", "agreement"), "derivation": ()}
RULES = ("q4_from_fy_less_q1_q3", "q4_from_fy_less_9m", "h2_from_fy_less_h1", "fy_from_quarters", "share_of_total",
         "remainder", "h1_from_q1_q2", "h2_from_q3_q4", "ttm_from_quarters", "ratio_from_components", "yoy_growth",
         "qoq_growth", "day_weighted_average", "trading_day_weighted_average", "denominator_weighted_average",
         "latest_snapshot", "bridge_reconciled_sum")


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _date(text) -> date | None:
    try:
        return date.fromisoformat(str(text)[:10])
    except ValueError:
        return None


def _locator_problem(kind: str, loc: dict, printed: str | None) -> str | None:
    missing = [name for name in REQUIRED[kind] if name not in loc or (loc[name] is None and name not in ("crop", "currency"))]
    if missing:
        return f"{kind} evidence lacks {', '.join(missing)}"
    foreign = sorted(set(loc) - set(REQUIRED[kind]) - set(OPTIONAL[kind]))
    if foreign:
        return f"{kind} locator carries fields of another kind: {', '.join(foreign)}"
    if kind == "xbrl":
        if not _QNAME.match(str(loc["concept"])):
            return "xbrl concept is not a QName"
        if not isinstance(loc["dimensions"], dict) or any(not _QNAME.match(str(a)) or not _QNAME.match(str(m)) for a, m in loc["dimensions"].items()):
            return "xbrl dimensions are not {axis QName: member QName}"
        period = loc["period"]
        if not isinstance(period, dict):
            return "xbrl period is not an instant or a start and end"
        if set(period) == {"instant"}:
            if not _date(period["instant"]):
                return "xbrl period instant is not a date"
        elif set(period) == {"start", "end"}:
            start, end = _date(period["start"]), _date(period["end"])
            if not start or not end or start > end:
                return "xbrl period start and end are not ordered dates"
        else:
            return "xbrl period is not an instant or a start and end"
        if not _DECIMALS.match(str(loc["decimals"])):
            return "xbrl decimals is not an integer or INF"
    elif kind == "table":
        if not _is_int(loc["table_index"]) or not _is_int(loc["row_index"]) or not _is_int(loc["column_index"]) \
                or min(loc["table_index"], loc["row_index"], loc["column_index"]) < 0:
            return "table indexes are not non-negative integers"
        header = loc["column_header"]
        if not isinstance(header, list) or not header or not all(isinstance(level, str) for level in header):
            return "table column_header is not a list of header levels"
        if not isinstance(loc["section"], list):
            return "table section is not a list"
        if loc["cell_text"] != printed:
            return "table cell_text differs from printed_text"
    elif kind == "text":
        if not _HEX64.match(str(loc["block_sha256"])):
            return "text block_sha256 is not a SHA-256"
        quote, value, offset = loc["quote"], loc["value_text"], loc["value_offset"]
        if not _is_int(offset) or quote[offset:offset + len(value)] != value:
            return "text value_text is not at value_offset in the quote"
        if value != printed:
            return "text value_text differs from printed_text"
        if not isinstance(loc["unit_words"], list):
            return "text unit_words is not a list"
    elif kind == "page":
        return _page_problem(loc)
    elif kind == "derivation":
        return _derivation_problem(loc)
    return None


def _page_problem(loc: dict) -> str | None:
    if (loc.get("page") is None) == (loc.get("image") is None):
        return "page evidence names exactly one page or image"
    if loc.get("page") is not None and (not _is_int(loc["page"]) or loc["page"] < 1):
        return "page number is not one-based"
    if loc["space"] not in ("pdf_points", "image_pixels"):
        return "page space is not pdf_points or image_pixels"
    if loc["origin"] not in ("top_left", "bottom_left"):
        return "page origin is not top_left or bottom_left"
    if loc["rotation"] not in (0, 90, 180, 270):
        return "page rotation is not 0, 90, 180 or 270"
    size = loc["page_size"]
    if not isinstance(size, dict) or not _is_number(size.get("width")) or not _is_number(size.get("height")) \
            or size["width"] <= 0 or size["height"] <= 0:
        return "page page_size is not a positive width and height"
    box = loc["bbox"]
    if not isinstance(box, list) or len(box) != 4 or not all(_is_number(v) for v in box) \
            or not (0 <= box[0] < box[2] <= size["width"] and 0 <= box[1] < box[3] <= size["height"]):
        return "page bbox is not inside the page"
    crop = loc["crop"]
    if crop is not None and (not isinstance(crop, dict) or not all(_is_number(crop.get(k)) for k in ("x", "y", "width", "height", "scale"))
                             or crop["width"] <= 0 or crop["height"] <= 0 or crop["scale"] <= 0):
        return "page crop is not {x, y, width, height, scale}"
    label = loc["label"]
    if not isinstance(label, dict) or not label.get("series") or not label.get("category"):
        return "page label lacks its series or category"
    if loc["value_source"] not in ("text_layer", "ocr", "printed_label"):
        return "page value_source is not a printed reading (text_layer, ocr, printed_label)"
    readers = loc["readers"]
    if not isinstance(readers, list) or not readers or not all(isinstance(r, dict) and r.get("reader") and r.get("version") and r.get("family") for r in readers):
        return "page readers are not [{reader, version, family}]"
    if loc["value_source"] == "ocr":
        agreement = loc.get("agreement")
        families = set(agreement.get("families") or []) if isinstance(agreement, dict) else set()
        if len(families) < 2 or not _is_int(agreement.get("agreeing")) or agreement["agreeing"] < 2:
            return "page ocr reading needs two agreeing OCR families"
    return None


def _derivation_problem(loc: dict) -> str | None:
    if loc["rule"] not in RULES:
        return "derivation rule is not a known rule"
    inputs = loc["inputs"]
    if not isinstance(inputs, list) or not inputs:
        return "derivation evidence lists no inputs"
    for item in inputs:
        for name in ("name", "observation_id", "event_id", "value", "unit", "basis_ref", "available_at"):
            if not isinstance(item, dict) or item.get(name) in (None, ""):
                return f"every derivation input names name, observation_id, event_id, value, unit, basis_ref and available_at (missing {name})"
        if not (re.match(r"^#[0-9]+$", str(item["event_id"])) or _UUID.match(str(item["event_id"]))):
            return "a derivation input's event_id is an event ID or #n"
        if not _date(item["available_at"]):
            return "a derivation input's available_at is not a time"
    latest = max(str(item["available_at"]) for item in inputs)
    if _date(loc["available_at"]) != _date(latest):
        return "derivation available_at is not the latest input's availability"
    return None


def evidence_problem(e: dict) -> str | None:
    kind = e.get("kind")
    if kind == "legacy":
        return "legacy evidence is written only by the migration"
    if kind not in REQUIRED:
        return f"unknown evidence kind {kind}"
    if not _CONFIG.match(str(e.get("reader_config") or "")):
        return "evidence lacks reader_config (sha256:<hex>)"
    if not e.get("reader") or not e.get("reader_version"):
        return "evidence lacks reader and reader_version"
    if e.get("disclosure_role") not in ("direct", "comparative", "recast"):
        return "evidence disclosure_role is not direct, comparative or recast"
    if e.get("completeness") not in ("reproducible", "partial"):
        return "native evidence completeness is reproducible or partial"
    loc = e.get("locator")
    if not isinstance(loc, dict):
        return f"{kind} evidence lacks its locator"
    reproducible = e["completeness"] == "reproducible"
    printed = e.get("printed_text")
    if kind != "derivation" and not printed:
        return f"{kind} evidence lacks the printed value"
    if reproducible or kind == "derivation":
        problem = _locator_problem(kind, loc, printed)
        if problem:
            return problem
    if kind == "page" and loc.get("value_source") == "ocr" and not e.get("models"):
        return "page ocr evidence lacks models"
    if e.get("models") is not None and (not isinstance(e["models"], list) or not all(
            isinstance(m, dict) and m.get("name") and m.get("revision") for m in e["models"])):
        return "evidence models are not [{name, revision, role}]"
    if kind == "derivation":
        if _date(e.get("source_published_at")) != _date(loc["available_at"]):
            return "derivation source_published_at is not its available_at"
        return None
    if reproducible:
        if not e.get("document_ref"):
            return "reproducible evidence lacks document_ref"
        if not _HEX64.match(str(e.get("document_sha256") or "")):
            return "reproducible evidence lacks document_sha256"
        if not e.get("accession") and not e.get("document"):
            return f"{kind} evidence lacks its document"
        check = e.get("verification")
        if not isinstance(check, dict) or check.get("method") != "reopened":
            return "reproducible evidence lacks its verification (the reader reopening the locator)"
        if check.get("reopened_text") != printed:
            return "verification reopened_text differs from printed_text"
    return None
