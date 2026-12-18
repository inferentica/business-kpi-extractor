"""Checks that a line's source is the line's, not only a cell or fact that happens to hold its figure.

A figure alone proves little: a table "in thousands" holds 0.62 (SNOW's non-GAAP EPS) within half a thousand of any
customer count, a table that states no scale holds an EPS that equals a segment's revenue at some power of a thousand
(EMR at a billion), and a dash equals every zero. So a source stands only when:
- its row is no per-share figure or share count, unless the line is one (SNOW's two customer counts, EQIX's "Basic FFO
  per share");
- its kind fits the line's unit: a percent line reads a percent (a percent cell, a fraction or "...Percentage" fact),
  a count line no money row, a money line no count fact;
- a table's scale is one something states: the table, its row, its column, a heading above the row, the document, or
  the row's unit words ("Bcf", "MMBoe");
- its cell is no dash or zero, and matches to the cell's own printed digit (0.62 at a thousand is 620 ± 5, not ± 500);
- its row (or fact) shares a word with the line, synonyms and acronyms folded; a generic row ("Revenue", "Total") is
  named by its column header, the heading above it or its table's caption. An owner override (`LineMapping.named`)
  clears this name check only, never the others;
- no other line of the list reads the same cell for a different figure.

`check` is run on every line source the derivation proves (owner/derive.py) and on every figure the refresh reads from
a stored source (owner/refresh.py), so a source stored before these checks can no longer write unchecked.
"""
from __future__ import annotations

import re

from ..documents.document import Document, Table, TextBlock, clean
from ..rules.scale import _TABLE_SCALE, _body_scale, _column_scale, _row_scale, _row_scale_words
from ..rules.table import _heading, _nearest_heading
from .measure import PER_SHARE, SHARE_COUNT, concept_problem
from .remainder import remainder_problems
from .resolve import _DASH, _first_data_row, row_label
from .sources import TableSource, XbrlSource

# --- words ------------------------------------------------------------------------------------------------------------

# Words every line of a table shares, which name no line: a row of only these is generic ("Total revenues", "Net sales").
GENERIC = frozenset("""
total totals net gross revenue revenues sale sales income operating operation operations segment segments amount amounts
other others consolidated company group business businesses result results line lines reported report adjusted gaap non
nongaap of and the in for from to by on at as per a an with its our all excluding including include includes item items
million millions thousand thousands billion billions usd dollar dollars us$ percent number numbers period quarter quarters
year years month months ended ending three six nine twelve fiscal current prior change changes increase decrease growth
continuing contract contracts customer customers sub subtotal unaudited approximately less plus value values data metric
metrics key highlight highlights summary financial financials statement statements table schedule reportable loss
losses
""".split())

# Words read as one: names and their short forms (US, U.S., United States, domestic).
_PHRASES = [
    (r"\bunited states\b|\bu\.\s?s\.(?:\s?a\.)?|\busa\b|\bdomestic\b|\bnorth american?\b(?=.*\bus\b)", " us "),
    (r"\bunited kingdom\b|\bu\.\s?k\.", " uk "),
    (r"\binternational\b|\bintl\.?\b|\boutside (?:the )?(?:us|u\.s\.|united states)\b|\bnon[- ]+u\.?s\.?(?!\w)|\bnon[- ]+us\b|\bforeign\b", " intl "),
    (r"\beurope,? (?:the )?middle east,? (?:and|&) africa\b", " emea "),
    (r"\basia[- ]pacific\b|\basia pac\b|\bapj\b", " apac "),
    (r"\blatin america\b", " latam "),
    (r"\brest of (?:the )?world\b|\b(?:all )?other (?:foreign )?countr(?:y|ies)\b|\bnon[- ]?north america\b", " intl "),
    (r"\bcorporate\b|\bunallocated\b|\breconciling\b|\beliminations?\b|\bintersegment\b", " corp "),
    (r"\bremaining performance obligations?\b", " rpo "),
    (r"\bannual(?:ized)? recurring revenues?\b", " arr "),
    (r"\baverage revenue per (?:user|unit|member|subscriber|account)\b", " arpu "),
    (r"\b(?:daily|monthly) active (?:users|uniques|people)\b", lambda m: " dau " if m.group(0).lower().startswith("d") else " mau "),
    (r"\bsame[- ]store\b|\bcomparable(?:[- ]store)?\b|\blike[- ]for[- ]like\b|\bcomps?\b", " comp "),
    (r"\bexchange[- ]traded funds?\b", " etf "),
    (r"\bassets under management\b", " aum "),
    (r"\bresearch and development\b", " rd "),
    (r"\bselling,? general and administrative\b", " sga "),
    (r"\bfree cash flow\b", " fcf "),
]
# One word for words of one meaning.
_SYNONYMS = {
    "client": "customer", "clients": "customer", "subscriber": "subscription", "subscribers": "subscription",
    "subs": "subscription", "membership": "member", "memberships": "member", "members": "member", "enrollment": "member",
    "headcount": "employee", "associates": "employee", "people": "employee", "staff": "employee",
    "shipment": "delivery", "shipments": "delivery", "deliveries": "delivery", "delivered": "delivery",
    "produced": "production", "output": "production", "booked": "booking", "bookings": "booking",
    "store": "store", "stores": "store", "locations": "store", "restaurants": "restaurant",
    "users": "user", "accounts": "account", "europe": "emea", "european": "emea", "eu": "emea", "asia": "apac",
    "americas": "america", "japanese": "japan", "chinese": "china", "canadian": "canada", "mexican": "mexico",
    "brazilian": "brazil", "indian": "india", "german": "germany", "french": "france", "british": "uk",
    "goods": "product", "merchandise": "product", "pharmaceutical": "pharma", "pharmaceuticals": "pharma", "biopharma": "pharma", "medical": "medtech",
    "devices": "device", "advertising": "ad", "ads": "ad", "advertisement": "ad", "software": "software",
    "services": "service", "products": "product", "hardware": "hardware", "systems": "system",
    "vehicle": "vehicle", "vehicles": "vehicle", "cars": "vehicle", "units": "unit",
    "oil": "crude", "liquids": "liquid", "gas": "gas", "ngl": "ngls", "nights": "night",
    "transactions": "transaction", "occupancy": "room", "rooms": "room", "lodging": "room", "orders": "order", "backlog": "backlog", "dau": "dau", "mau": "mau",
}


# ISO 3166 codes XBRL country members use (srt:JP, country:GB): read as the country's name.
COUNTRIES = dict(pair.replace("_", " ").split("=") for pair in """
US=United_States GB=United_Kingdom UK=United_Kingdom CN=China JP=Japan KR=Korea TW=Taiwan DE=Germany FR=France
IT=Italy ES=Spain NL=Netherlands CH=Switzerland SE=Sweden NO=Norway DK=Denmark FI=Finland IE=Ireland BE=Belgium
AT=Austria PL=Poland PT=Portugal GR=Greece CZ=Czech HU=Hungary RO=Romania TR=Turkey RU=Russia UA=Ukraine IL=Israel
CA=Canada MX=Mexico BR=Brazil AR=Argentina CL=Chile CO=Colombia PE=Peru VE=Venezuela EC=Ecuador PA=Panama PR=Puerto
AU=Australia NZ=Zealand IN=India SG=Singapore MY=Malaysia TH=Thailand ID=Indonesia PH=Philippines VN=Vietnam
HK=Hong MO=Macau PK=Pakistan BD=Bangladesh LK=Lanka ZA=Africa NG=Nigeria EG=Egypt KE=Kenya MA=Morocco AE=Emirates
SA=Saudi QA=Qatar KW=Kuwait PG=Papua LU=Luxembourg BM=Bermuda KY=Cayman CR=Costa GT=Guatemala DO=Dominican
""".split())


def _split_camel(text: str) -> str:
    return re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[0-9])(?=[A-Z][a-z])|(?<=[A-Z])(?=[A-Z][a-z]{2,})", " ", text)


def _fold(text: str) -> str:
    text = " " + clean(text or "").replace("\\", "").replace("&", " and ") + " "
    for pattern, replacement in _PHRASES:
        text = re.sub(r"\s+", " ", re.sub(pattern, replacement, text, flags=re.I))
    return text


def _stem(word: str) -> str:
    word = _SYNONYMS.get(word, word)
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    word = _SYNONYMS.get(word, word)
    return word[:6] if len(word) > 6 else word


def words(text: str) -> set[str]:
    """A label's words, folded: lower case, synonyms and short forms one word, stems of six letters."""
    found = set()
    for word in re.findall(r"[a-z][a-z0-9$]*|\d+[a-z]+", _fold(text).lower()):
        if len(word) < 2:
            continue
        found.add(_stem(word))
    return found


def specific(text: str) -> set[str]:
    """A label's words that can name one line (not "total", "revenue", "net")."""
    return {word for word in words(text) if word not in {_stem(w) for w in GENERIC}}


def _acronyms(text: str) -> set[str]:
    """The initials of a label's runs of capitalised or plain words ("Annual Recurring Revenue" is "arr"), and the
    capitalised short forms it prints ("ISG", "cRPO")."""
    plain = re.sub(r"\([^)]*\)", " ", _split_camel(clean(text or "").replace("\\", "")))
    found = {word.lower() for word in re.findall(r"\b[A-Za-z]{0,2}[A-Z]{2,6}s?\b", clean(text or "")) if len(word) >= 2}
    tokens = [word for word in re.findall(r"[A-Za-z]+", plain) if word.lower() not in ("and", "of", "the", "for", "in")]
    for size in range(2, 6):
        for start in range(0, len(tokens) - size + 1):
            found.add("".join(word[0] for word in tokens[start:start + size]).lower())
    return {word.rstrip("s") if len(word) > 3 else word for word in found}


def _key_words(key: str) -> set[str]:
    """A line key's words ("pk_dom_heli" gives dom, heli): parts of three letters or more."""
    return {_stem(part) for part in re.split(r"[_\W]+", (key or "").lower()) if len(part) >= 3}


def affinity(line_text: str, row_text: str, context: str = "", line_key: str = "") -> bool:
    """Whether a row (or fact) names the line: a specific word in common, or one's initials the other's word. A generic
    row is named by its context (column header, heading, caption); a generic line (just "Revenue") by any word. The
    line's label is tried whole and without its notes in brackets ("Other (excluding Foxtel)" is an "Other" line)."""
    core = clean(re.sub(r"\([^)]*\)", " ", line_text or ""))
    if _affinity(line_text, row_text, context) or (core and core != line_text and _affinity(core, row_text, context)):
        return True
    keys = " ".join(_key_words(line_key))
    return bool(keys) and bool(specific(keys)) and _affinity(keys, row_text, context)


def _prefix(a: str, b: str) -> int:
    size = 0
    while size < min(len(a), len(b)) and a[size] == b[size]:
        size += 1
    return size


def _affinity(line_text: str, row_text: str, context: str) -> bool:
    line_specific = specific(line_text)
    row_specific = specific(row_text)
    if not row_specific:
        row_specific = specific(context) or row_specific
    if not line_specific:
        # A line named only by generic words ("Other", "Net sales"): a row naming something else is not it ("Interest
        # expense" is no "Other"); a generic row is, where its row or context shares a word.
        if specific(row_text):
            return bool(words(line_text) & words(row_text))
        return bool(words(line_text) & (words(row_text) | words(context)))
    if line_specific & row_specific:
        return True
    # A name the other prints run together ("McLane" in "Mc Lane Company"): a long word of one inside the other's letters.
    squash = lambda text: re.sub(r"[^a-z0-9]", "", _fold(text).lower())
    named_by = squash(row_text) if specific(row_text) else squash(f"{row_text} {context}")
    if any(len(word) >= 5 and word.lower() in named_by for word in re.findall(r"[A-Za-z]+", line_text or "")
           if _stem(word.lower()) in line_specific):
        return True
    # Prefix agreement on longer words ("subscr" in both), and initials either way ("ARR", "cRPO", "ISG").
    if any(_prefix(a, b) >= max(4, 0.8 * min(len(a), len(b))) for a in line_specific for b in row_specific):
        return True
    # Initials count only against a short form printed in capitals ("ARR", "AMEA", "cRPO"), three letters or more.
    named_row = row_text if specific(row_text) else f"{row_text} {context}"
    line_acr, row_acr = _acronyms(line_text), _acronyms(named_row)
    return bool({a for a in line_acr & _capitals(named_row) if len(a) >= 3}
                | {a for a in row_acr & _capitals(line_text) if len(a) >= 3})


def _capitals(text: str) -> set[str]:
    """The short forms a text prints in capitals: "ARR", "AMEA", "cRPO", "OEMs"."""
    return {word.lower().rstrip("s") if len(word) > 3 else word.lower()
            for word in re.findall(r"\b[a-z]?[A-Z]{2,6}s?\b", clean((text or "").replace("\\", "")))}


# --- kinds ------------------------------------------------------------------------------------------------------------

_PER_SHARE_CONCEPT = re.compile(r"PerShare|PerBasicShare|PerDilutedShare|PerUnit(?!s?Sold)|PerOutstandingUnit"
                                r"|EarningsPerShare|IncomeLossFromContinuingOperationsPer", re.I)
_SHARES_CONCEPT = re.compile(r"WeightedAverage(?:Number)?(?:Of)?(?:Diluted|Basic)?(?:Shares|Units)|SharesOutstanding"
                             r"|SharesIssued|NumberOfShares|StockRepurchased.*Shares|TreasuryStockShares|SharesPaidForTax"
                             r"|CommonStockShares", re.I)
_COUNT_CONCEPT = re.compile(r"NumberOf|Count\b|Headcount|Employees", re.I)
_PERCENT_CONCEPT = re.compile(r"Percent|Percentage|Rate\b|Rate[A-Z]|Ratio|Margin|Growth|Yield|Proportion|Change", re.I)
_MONEY_CONCEPT = re.compile(r"Revenue|Sales|Income|Profit|Loss|Expense|Cost|Assets|Liabilit|Cash|Payments|Proceeds|Earnings"
                            r"|Equity|Debt|Dividend|Amount|Value|Receivable|Payable|Backlog|Obligation", re.I)
# A row printing money: its own "$", or a money word, unless it counts something ("Customers with revenue over $1M").
_MONEY_ROW = re.compile(r"\$|€|£|¥|\brevenues?\b|\bsales\b|\bincome\b|\bprofit\b|\bearnings\b|\bexpenses?\b|\bcosts?\b|\bebitda\b"
                        r"|\bcash\b|\bdividends?\b|\bmargin\b|\bgains?\b|\bebita\b|\bfees?\b", re.I)
_COUNT_ROW = re.compile(r"\b(?:customers?|clients?|subscri\w*|users?|members?|memberships?|accounts?|stores?|locations?"
                        r"|restaurants?|units?|employees?|headcount|number of|count|#|households?|patients?|subscribers?"
                        r"|merchants?|sellers?|buyers?|hosts?|advertisers?|nights?|trips?|orders?|transactions?|deliveries"
                        r"|vehicles?|aircraft|rigs?|wells?|properties|hotels?|rooms?|cards?|lives|policies|contracts?"
                        r"|partners?|developers?|organizations?|companies|enterprises?|tons?|barrels?|bcf|mmboe|boe|miles?|kwhs?|mwhs?|gwhs?"
                        r"|volumes?|ounces?|passengers?|seats?|flights?|shipments?|carloads?|loads?|gallons?)\b|\bcount\b", re.I)
_PERCENT_WORDS = re.compile(r"%|\bpercent\w*|\bmargins?\b|\brates?\b|\bgrowth\b|\bchange\b|\bshare of\b|\bratio\b|\byield\b"
                            r"|\bmix\b|\bbps\b|\bbasis points\b|\bpts?\b|\bcomp(?:arable)?\b|\bincrease\b|\bdecrease\b"
                            r"|\butili[sz]ation\b|\boccupancy\b|\bretention\b|\bchurn\b|\bload factor\b|\b(?:%|pct)\b", re.I)


def _line_text(line: dict) -> str:
    return f"{line.get('kpi_label') or ''}"


def _per_share_line(line: dict) -> bool:
    text = f"{_line_text(line)} {line.get('kpi_key') or ''}".replace("_", " ")
    return bool(PER_SHARE.search(text) or SHARE_COUNT.search(text) or re.search(r"\bshares?\b|\bdividends?\b|\bbook value\b", text, re.I))


def _unit(line: dict) -> str:
    return (line.get("unit") or "currency").lower()


def _row_text(source) -> str:
    if isinstance(source, XbrlSource):
        return " ".join(_split_camel(c) for c in source.concepts)
    return _unregex(source.row)


def _member_text(source: XbrlSource) -> str:
    parts = []
    for member in source.members.values():
        text = _split_camel(re.sub(r"(Segments?)?Member$", "", member))
        parts.append(" ".join(COUNTRIES.get(word, word) if re.fullmatch(r"[A-Z]{2}", word) else word for word in text.split()))
    return " ".join(parts)


def _unregex(pattern: str) -> str:
    """A stored row pattern as words: "Table [Gg]ames [Ww]in" is "Table games win"."""
    text = re.sub(r"\[([A-Za-z])[A-Za-z]\]", r"\1", pattern or "")
    text = re.sub(r"\\[sdwSDW][*+?]?|\(\?[:!=<]*|[()|*+?^$]|\.\*|\{\d*,?\d*\}", " ", text)
    return _footnotes(clean(text.replace("\\", "")))


def _footnotes(label: str) -> str:
    """A label without the footnote digits printed onto its words: "Operating Gain1,2" is "Operating Gain"."""
    return re.sub(r"(?<=[a-z]{3})\d{1,2}(?:,\d{1,2})*\b", "", label or "")


def _kind_problems(line: dict, source) -> list[str]:
    """The unit and per-share checks a source fails on its own (its row, fact and settings, no document)."""
    problems = []
    unit, total = _unit(line), bool(line.get("total"))
    label = _row_text(source)
    if isinstance(source, TableSource):
        if not _per_share_line(line) and (PER_SHARE.search(label) or SHARE_COUNT.search(label)):
            problems.append(f"its row {label!r} is a per-share figure or share count, the line is not")
        if unit == "percent" and source.unit != "percent" and source.scale != 1.0:
            problems.append(f"a percent line read from a {source.unit} row at scale {source.scale:g}")
        if unit != "percent" and source.unit == "percent":
            problems.append(f"a {unit} line read from a percent cell")
        if unit in ("count", "ratio") and source.unit == "amount" and _MONEY_ROW.search(label) and not _COUNT_ROW.search(label) \
                and not total:
            problems.append(f"a {unit} line read from a money row {label!r}")
        if unit == "ratio" and source.scale != 1.0:
            problems.append(f"a ratio read at scale {source.scale:g}")
    else:
        concepts = " ".join(source.concepts)
        if not _per_share_line(line) and (_PER_SHARE_CONCEPT.search(concepts) or _SHARES_CONCEPT.search(concepts)):
            problems.append(f"its fact {concepts} is a per-share figure or share count, the line is not")
        elif unit in ("percent", "ratio") and source.scale != 100.0 and not _PERCENT_CONCEPT.search(concepts):
            problems.append(f"a {unit} line read from {concepts}, which is no percent")
        elif unit not in ("percent", "ratio") and re.search(r"Percent(?:age)?(?:[A-Z\d]|$)", concepts):
            problems.append(f"a {unit} line read from the percent fact {concepts}")
        elif unit == "currency" and _COUNT_CONCEPT.search(concepts) and not _MONEY_CONCEPT.search(concepts):
            problems.append(f"a money line read from the count {concepts}")
        elif unit == "count" and _MONEY_CONCEPT.search(concepts) and not _COUNT_CONCEPT.search(concepts) \
                and not re.search(r"Units|Volume|Quantity|Barrels|Tons|Production", concepts):
            problems.append(f"a count line read from the money fact {concepts}")
    return problems


def _name_problem(line: dict, source, context: str = "", column: str = "", concept: bool = False) -> str | None:
    if line.get("total") or not _line_text(line).strip():
        # A group's total is named for its group; a line with no label has no name to check.
        return None
    if isinstance(source, XbrlSource):
        if source.members:
            # A fact on a member is the filer's own tag for a part: standard members ("ProductMember", "Sales Channel
            # Through Intermediary") name lines in the filer's words, so the member is not checked, but its concept is:
            # it must be the line's measure where a source is found anew (owner/measure.py; ED's capital expenditure and AFUDC
            # facts took segments' revenue lines).
            return concept_problem(line, source) if concept else None
        row = _row_text(source)
    else:
        row = _row_text(source)
        column = " ".join(filter(None, [column, _unregex((source.column_header or "").replace("(?<!\\w)", "").replace("(?!\\w)", ""))]))
        context = " ".join(filter(None, [context, (source.section or "").replace("\\", ""),
                                         (source.column_header or "").replace("\\", "").replace("(?<!w)", "").replace("(?!w)", ""),
                                         source.anchor.replace("\\", "")]))
    if affinity(_line_text(line), row, context, line.get("kpi_key") or ""):
        return None
    if column and specific(column) and affinity(_line_text(line), column, "", line.get("kpi_key") or ""):
        # A row of a table whose columns are the lines ("United States | International" over "Total revenues").
        return None
    return f"its {'fact' if isinstance(source, XbrlSource) else 'row'} {row!r} shares no word with the line " \
           f"{_line_text(line)!r}"


def kind_problems(line: dict, source) -> list[str]:
    """The per-share, share and unit checks alone: what no owner naming and no document context can clear."""
    return _kind_problems(line, source) if source is not None else []


def source_problems(line: dict, source, named: str | None = None, context: str = "", column: str = "",
                    concept: bool = False) -> list[str]:
    """What a source fails on its own: per-share or share rows for other lines, units that do not fit, and (unless the
    owner `named` it) a row that shares no word with the line (nor does its column)."""
    if source is None:
        return []
    problems = _kind_problems(line, source)
    if not named and (problem := _name_problem(line, source, context, column, concept)):
        problems.append(problem)
    return problems


# --- cells ------------------------------------------------------------------------------------------------------------

def cell_of(document: Document | None, found) -> tuple[Table, int, int, str] | None:
    """The table, row, column and text of the cell a table reading took (its locator)."""
    locator = getattr(found, "locator", None) or {}
    if document is None or "table" not in locator:
        return None
    table = document.tables.get(locator["table"])
    if table is None:
        return None
    row, col = locator.get("row"), locator.get("col")
    if row is None or col is None:
        return None
    return table, row, col, table.cell(row, col) or ""


def _step(cell: str | None) -> float:
    """The last printed digit's worth: 0.01 for "0.62", 1 for "1,234"; nothing for a dash, which prints no digit."""
    if cell is not None and not re.search(r"\d", cell):
        return 0.0
    digits = re.search(r"\.(\d+)", cell or "")
    return 10.0 ** -len(digits.group(1)) if digits else 1.0


def _rounding(stored: float) -> float:
    """Half the stored figure's own last digit (a figure stored from "3.4 million"), never more than 0.5% of it."""
    value = abs(stored)
    if value < 1 or value != int(value):
        return 0.0
    unit = 1
    while value % (unit * 10) == 0 and unit < 1e12:
        unit *= 10
    return min(unit / 2, 0.005 * value) if unit >= 10 else 0.0


def tolerance(cell: str | None, scale: float, stored: float) -> float:
    """How far a cell read at a scale may be from the stored figure: half its last printed digit at that scale (0.62 at
    a thousand is 620 ± 5, never ± 500), or the stored figure's own rounding."""
    return max(0.5 * _step(cell) * scale, _rounding(stored), 1e-9 * abs(stored))


# Unit words that state a scale: production in billions of cubic feet, millions of barrels of oil equivalent.
_UNIT_SCALES = [
    (re.compile(r"\b(?:bcf[ed]?|bcfe/?d|bbtu(?:/d)?|billion cubic feet)\b", re.I), 1e9),
    (re.compile(r"\b(?:mmboe(?:/?d)?|mmbbls?(?:/?d)?|mmcf[ed]?(?:/?d)?|mmcfe/?d|mmbtu|mmtons?|million (?:tons|tonnes|barrels|"
                r"units|ounces|cubic feet))\b", re.I), 1e6),
    (re.compile(r"\b(?:mboe[d]?(?:/?d)?|mbbls?(?:/?d)?|mbd|mbpd|mcf[ed]?(?:/?d)?|mbtu|kbbl|kboe|kbd|thousand (?:tons|tonnes|"
                r"barrels|units|ounces))\b|\b000s?\b|\(000\)", re.I), 1e3),
]
_SCALE_TEXT = re.compile(r"\b(?:in\s+|amounts?\s+in\s+|\$\s*in\s+|\(\s*)?(?P<word>thousands|millions|billions)\b", re.I)
_SCALE_WORD = {"thousands": 1e3, "millions": 1e6, "billions": 1e9}
_SCALE_WORDS_OF = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "mn": 1e6, "mm": 1e6, "bn": 1e9}


def document_scales(document: Document) -> set[float]:
    """Every amount scale a document states somewhere ("(Dollars in millions)" atop Emerson's release, whose segment
    tables state none themselves), read once per document."""
    cached = getattr(document, "_stated_scales", None)
    if cached is not None:
        return cached
    found = set()
    for item in [*document.blocks.values(), *document.tables.values()]:
        text = item.text if isinstance(item, TextBlock) else f"{item.context} {' '.join(' '.join(r) for r in item.rows[:3])}"
        for match in _TABLE_SCALE.finditer(text):
            if (scale := _SCALE_WORDS_OF.get(match.group("word").lower().rstrip("s"))) is not None:
                found.add(scale)
    try:
        document._stated_scales = found
    except AttributeError:
        pass
    return found


def stated_scales(document: Document | None, table: Table, index: int, col: int) -> set[float]:
    """The scales a cell may be read at, where its table declares none: as printed (1), or a scale its row, its column,
    a heading above it, its table's caption, the document or the row's unit words state ("(in millions)", "(000s)",
    "Bcf", "MMBoe", "in millions of U.S. dollars"). Never a scale nothing states."""
    scales = {1.0}
    row = table.rows[index] if 0 <= index < len(table.rows) else []
    label = " ".join(row[:1])
    if (scale := _row_scale(label)) is not None:
        scales.add(scale)
    if (scale := _column_scale(table, index, col)) is not None:
        scales.add(scale)
    for found in _body_scale(table, index, col):
        if found:
            scales.add(found[0])
    if (heading := _row_scale_words(_nearest_heading(table, index))) is not None:
        scales.add(heading[0])
    if (declared := table.declared_scale()) is not None:
        scales.add(declared)
    if document is not None:
        scales |= document_scales(document)
    first = _first_data_row(table)
    header = " ".join(_heading(cells, col) for cells in table.rows[:first] if col < len(cells))
    # The header rows' own labels too: Elevance's "Medical Membership (in thousands)" heads its date row.
    header += " " + " ".join(cells[0] for cells in table.rows[:min(first, index)] if cells)
    # A unit column beside the figures ("MBOED", "MMCFD": Chevron's selected operating data).
    units = " ".join(cell for cell in row[1:] if cell and not re.search(r"\d", cell))
    for text in (label, header, units):
        for pattern, scale in _UNIT_SCALES:
            if pattern.search(text):
                scales.add(scale)
    for match in _SCALE_TEXT.finditer(f"{clean(table.context[-200:])} {header}"):
        scales.add(_SCALE_WORD[match.group("word").lower()])
    return scales


def _headings(table: Table, index: int) -> str:
    """The heading rows just above a row's block of figures inside its table ("Per share data:", "Net revenue:"): the
    first run of labels with no figures above it, never a scale line ("(In millions, except per share data)")."""
    headings, seen_heading = [], False
    for at in range(index - 1, -1, -1):
        cells = table.rows[at]
        label = row_label(cells[0]) if cells else ""
        figures = any(re.search(r"\d", cell or "") for cell in cells[1:]) if cells else False
        if label and not figures:
            if not re.search(r"\b(?:in|amounts in)\s+(?:thousands|millions|billions)\b|\bexcept\b", label, re.I):
                headings.append(label)
            seen_heading = True
            if len(headings) >= 2:
                break
        elif seen_heading or not label:
            break
    return " ".join(headings)


def _column_text(table: Table, index: int, col: int) -> str:
    """A column's own header words, dates and durations left out ("United States", "GM Financial")."""
    from .resolve import _dates, _duration
    cells = [row[col] for row in table.rows[:_first_data_row(table)] if col < len(row) and row[col]]
    return " ".join(cell for cell in cells if not _dates(cell) and not _duration(cell) and re.search(r"[A-Za-z]{2}", cell))


def _context(table: Table, index: int, col: int) -> str:
    """The words that name a generic row: its column's header, the heading rows above it, the table's caption."""
    header = " ".join(_heading(cells, col) for cells in table.rows[:_first_data_row(table)] if col < len(cells))
    return " ".join([header, _headings(table, index), clean(table.context[-160:])])


def _nonzero(line: dict) -> bool:
    """Whether the stored figure is, or may be, other than zero: a stored 0.0 (NDAQ's corporate revenue, Q2 2026) is a
    figure a dash agrees with; a line with no figure is held to the stricter side."""
    return line.get("value") is None or float(line["value"]) != 0


def check(line: dict, source, found=None, document: Document | None = None, named: str | None = None) -> list[str]:
    """Everything a source fails for its line: its own checks (source_problems) and, given the figure it read and the
    document, the cell's (a dash or zero, a percent line's cell that is no percent, a scale nothing states, a generic
    row its header and headings do not name for the line)."""
    if source is None:
        return []
    located = cell_of(document, found) if isinstance(source, TableSource) and found is not None else None
    context = _context(*located[:3]) if located else ""
    column = _column_text(*located[:3]) if located else ""
    problems = source_problems(line, source, named, context, column)
    if found is not None and getattr(found, "status", None) == "one" and found.value == 0 \
            and _nonzero(line):
        problems.append("it gives a dash or zero, which proves nothing")
    if located is None:
        return problems
    table, index, col, cell = located
    if _DASH.match((cell or "").strip().lstrip("$").strip()) and _nonzero(line):
        if "it gives a dash or zero, which proves nothing" not in problems:
            problems.append("its cell is a dash")
    label = _footnotes(row_label(table.rows[index][0])) if table.rows[index] else ""
    if not _per_share_line(line) and not specific(label) and PER_SHARE.search(_headings(table, index)):
        problems.append(f"its row {label!r} sits under a per-share heading")
    # US tables print "%" on a column's first figure only (MO's retail shares: "13.1%", then "5.1").
    column_percent = any("%" in (table.cell(r, col) or "") for r in range(len(table.rows)))
    if _unit(line) == "percent" and "%" not in cell and not column_percent \
            and not _PERCENT_WORDS.search(f"{label} {_context(table, index, col)}"):
        problems.append(f"its cell {cell!r} is no percent")
    if source.unit != "percent" and source.scale != 1.0:
        declared = table.declared_scale() or (document.default_scale() if document is not None else None)
        if declared != source.scale and source.scale not in stated_scales(document, table, index, col):
            problems.append(f"it is read at {source.scale:g}, a scale nothing in its table states")
    return problems


def shared_cells(readings: dict) -> dict[str, str]:
    """Lines reading the very cell (or fact) another line reads in the same filing: each with one of the others."""
    by_cell: dict[tuple, list[str]] = {}
    for key, reading in readings.items():
        found = reading.found
        if getattr(found, "status", None) != "one" or reading.ref is None:
            continue
        locator = found.locator or {}
        if "table" in locator:
            where = (reading.ref.accession, "table", locator["table"], locator.get("row"), locator.get("col"))
        elif "concepts" in locator:
            where = (reading.ref.accession, "xbrl", locator.get("concept") or tuple(locator["concepts"]),
                     tuple(sorted((locator.get("members") or {}).items())), locator.get("duration"), locator.get("scale", 1.0))
        else:
            continue
        by_cell.setdefault(where, []).append(key)
    shared = {}
    for keys in by_cell.values():
        if len(keys) > 1:
            for key in keys:
                shared[key] = next(other for other in keys if other != key)
    return shared


def same_period_rows(values: list[dict], line, other) -> tuple[dict, dict]:
    """Two lines' stored figures for the newest period both store, else their newest rows: HEICO's eliminations, one cell
    in three tables, held FY 2026 when one line's Q4 was compared with another's Q3 (2026-12-17)."""
    def stored(target):
        return {(str(v["fiscal_year"]), v["fiscal_period"]): v for v in values if v.get("owner_decision")
                and v["group_key"] == target.group and v["kpi_key"] == target.kpi and v.get("value") is not None}
    mine, theirs = stored(line), stored(other)
    if not (common := [key for key in mine if key in theirs]):
        return line.template, other.template
    newest = max(common, key=lambda key: str(mine[key].get("period_end") or ""))
    return mine[newest], theirs[newest]


def shared_sources(lines: dict) -> list[tuple[str, str]]:
    """Pairs of lines whose stored sources are the same cell or fact (on the same side): one is not its line's, or both
    are one figure stored twice."""
    seen: dict[tuple, str] = {}
    pairs = []
    for key, mapping in lines.items():
        for side in ("release", "report", "interim"):
            source = getattr(mapping, side, None)
            if source is None:
                continue
            ident = (side, source.model_dump_json())
            if ident in seen:
                pairs.append((seen[ident], key))
            else:
                seen[ident] = key
    return pairs


def group_problems(sources, breakdowns, releases=()) -> list[tuple[str, str, str]]:
    """A breakdown's sides that read lines with no total to tie them, each as (group, side, why): a breakdown with a
    `release` line source and no `release_total` (or `report`/`interim` sources and no `report_total`) holds every
    figure that side reads, however right, until a filing with a total replaces it (VEEV's Q3 FY2027 release rows,
    2026-12-04: its type and product tables had a report total only). `sources` is an OwnerSources; `breakdowns` the
    group keys whose rows are a revenue breakdown. A total backed by a release remainder is a release total like any
    other; a remainder that cannot serve it, or does not resolve against one of `releases` ((document, period end) pairs),
    is listed under the side "remainder" (owner/remainder.py)."""
    problems = remainder_problems(sources, releases)
    for group in sorted(set(breakdowns)):
        mapping = sources.group(group)
        lines = [m for key, m in sources.lines.items() if key.split(".")[0] == group]
        if any(m.release is not None for m in lines) and mapping.release_total is None:
            problems.append((group, "release", f"{group}: its lines read the release, and no release total is mapped, "
                             "so every release figure is held until the report"))
        if any(m.report is not None or m.interim is not None for m in lines) and mapping.report_total is None:
            problems.append((group, "report", f"{group}: its lines read the report, and no report total is mapped, so "
                             "every report figure is held"))
    return problems
