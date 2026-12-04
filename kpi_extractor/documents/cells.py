"""Cell and passage text as the readers compare it: whitespace collapsed, non-breaking spaces as spaces."""
from __future__ import annotations

import re

_WHITESPACE = re.compile(r"\s+")


def clean(text: str) -> str:
    return _WHITESPACE.sub(" ", text.replace("\xa0", " ")).strip()
