"""How a source's anchor is matched against the text around a table."""
from __future__ import annotations

import re

# An anchor's escaped spaces, one or more in a row, with the invisible characters among them.
_ANCHOR_GAP = re.compile(r"(?:\\ |\s|[​-‍⁠﻿])+")


def anchor_pattern(anchor: str) -> re.Pattern:
    """An anchor as it is matched: the characters that print nothing are no part of its words, and a run of spaces is
    one. Kroger's 10-Q put zero-width spaces between "RESULTS OF OPERATIONS" and "Sales", which a stored anchor kept;
    the next 10-Q's page number then stood between them and no table was found (Q3 2026)."""
    return re.compile(_ANCHOR_GAP.sub(r"\\ ", anchor).strip().removeprefix("\\ ").removesuffix("\\ ").strip(), re.I)
