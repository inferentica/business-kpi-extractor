"""How a figure read from a cell or a fact is kept: its rounding, how a reason quotes it, and the cells not to be read."""
from __future__ import annotations

import re

# "6,8%" (Charles River's Q4 2017 release prints every percent so): a comma for a decimal point, which would read as 6.
_DECIMAL_COMMA = re.compile(r"(?<![\d,.])\d{1,3},\d{1,2}(?!\d)")


def decimal_comma(text: str | None) -> bool:
    """Whether the cell's figure has a comma where its decimal point belongs: it is left to a person."""
    return bool(_DECIMAL_COMMA.search(text or ""))


def round_value(value: float, scale: float = 1.0) -> float:
    """Preserve precision for sub-dollar unit metrics and cents-scaled readings (e.g. 17.72 cents -> 0.1772, 30.5 cents
    -> 0.305) while keeping 2 decimal places for ordinary amounts."""
    if scale < 1.0 or (value != 0 and abs(value) < 1.0):
        return round(value, 6 if abs(value) < 0.01 else 4)
    return round(value, 2)


def fmt_value(value: float) -> str:
    return f"{value:,.4g}" if 0 < abs(value) < 1.0 else f"{value:,.0f}"
