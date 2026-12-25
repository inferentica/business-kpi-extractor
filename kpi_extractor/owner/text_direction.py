"""The sign a growth sentence gives its figure in words: PTC's "PLM ARR decreased 2% (1% constant currency)" is -2 and -1,
"grew 4% (1% decrease in constant currency)" is 4 and -1.

The verb before the sentence's first figure gives every figure its direction; a noun printed right after a figure
("5% increase in constant currency") gives that figure its own. No direction word, or two that disagree before the
figure ("decreased, after it grew, 4%"), gives none, and the caller reads nothing.
"""
from __future__ import annotations

import re

_UP = r"grew|grow|grown|increased|increase|increases|rose|up|growth"
_DOWN = r"decreased|decrease|decreases|declined|decline|declines|fell|down"
_WORD = re.compile(rf"\b(?:(?P<up>{_UP})|(?P<down>{_DOWN}))\b", re.I)
_AFTER = re.compile(rf"\s*(?:(?P<up>{_UP})|(?P<down>{_DOWN}))\b", re.I)
# The next figure's own verb ("decreased 5% in the Americas and grew 4% in Europe") is not this one's noun: a noun follows
# its figure with nothing between them.


def direction(text: str, phrase_end: int, first_figure: int, figure_end: int) -> tuple[int, str] | None:
    """(1 or -1, the word) for the figure ending at `figure_end`, in a sentence whose phrase ends at `phrase_end` and whose
    first figure starts at `first_figure`; None when the words give no single direction."""
    if own := _AFTER.match(text, figure_end):
        return (1 if own.group("up") else -1), own.group(0).strip()
    found = list(_WORD.finditer(text, phrase_end, first_figure))
    signs = {1 if match.group("up") else -1 for match in found}
    return (signs.pop(), found[0].group(0)) if len(signs) == 1 else None
