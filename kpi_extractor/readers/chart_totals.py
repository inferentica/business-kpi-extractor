"""The total a chart slide prints beside its pies (ASML's "Net system sales / 8.4 billion" under each quarter's label):
found by where it is printed, never by its number. The slide's quarter label is the pie's printed category; under it
stands the subject's name ("Netsystemsales" as read) and under that the amount with its scale word. The label is a
printed label (evidence `page`, `value_source: printed_label`, readers/charts.py `chart_label_evidence`), with the
amount's digits as printed text and the scale word apart; a slide that prints no such total gives None. It works on the
chart reader's words and pie (duck-typed: `text`, box, `cx`/`cy`; `subject`, `labels`) and imports no other reader."""
from __future__ import annotations

import re


_AMOUNT = re.compile(r"^(?P<number>\d{1,3}(?:,\d{3})*(?:\.\d+)?)\s*(?P<scale>billion|million|thousand|bn|mn)$", re.I)
_REACH = 60  # pixels: the subject's name stands just under the quarter, the amount just under the name


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _under(words: list, above, test):
    below = [w for w in words if w is not above and 0 <= w.cy - above.cy <= _REACH and abs(w.cx - above.cx) <= _REACH
             and test(w)]
    return min(below, key=lambda w: w.cy - above.cy) if len(below) >= 1 else None


def printed_total(words: list, pie) -> dict | None:
    """The total's printed label fields (`text`, `bbox`, `series`, `category`, `header`: a readers/charts.py
    `PrintedLabel`) and its `scale` word, for a pie, or None. The pie's labels name its printed category."""
    categories = {label.category for label in pie.labels.values()}
    if len(categories) != 1:
        return None
    (category,) = categories
    quarters = [w for w in words if _squash(w.text) == _squash(category)]
    if len(quarters) != 1:
        return None
    name = _under(words, quarters[0], lambda w: _squash(w.text) == _squash(pie.subject))
    amount = _under(words, name, lambda w: _AMOUNT.match(w.text.strip()) is not None) if name else None
    if amount is None:
        return None
    match = _AMOUNT.match(amount.text.strip())
    share = len(match["number"]) / len(amount.text.strip())        # the digits' part of the word's box, left to right
    box = (amount.x0, amount.y0, amount.x0 + (amount.x1 - amount.x0) * share + 2, amount.y1)
    header = next(iter(pie.labels.values())).header
    return {"text": match["number"], "bbox": box, "series": name.text.strip(), "category": category, "header": header,
            "scale": match["scale"].lower()}
