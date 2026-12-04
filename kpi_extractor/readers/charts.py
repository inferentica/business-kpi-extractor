"""Breakdowns a company shows only as charts: ASML's "Net system sales breakdown" slide gives technology, end-use and
region as pie charts whose labels and percentages are part of the picture, so no text of the filing carries them.

The slide is read with a local OCR model (no AI service), and the words are put back into charts by where they stand:
a column per chart title, a row per quarter. A pie is kept only when its shares add up to a whole."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import unescape

from ..documents import local_ocr
from ..documents.local_ocr import recognize
from ..documents.page_records import PageSource, page_evidence
from ..evidence import Evidence, ModelRef, PageLocator, PageReader

_SLIDE = re.compile(r"<img[^>]+src=\"([^\"]+\.(?:jpe?g|png))\"[^>]*>\s*<div[^>]*>\s*<font[^>]*>(.*?)</font>", re.I | re.S)
_BREAKDOWN = re.compile(r"\bbreakdown\b", re.I)
# "Q2 2026" on newer slides, "Q1'26" on older ones.
_QUARTER = re.compile(r"^Q([1-4])[’'`]?((?:19|20)?\d{2})$")
_SHARE = re.compile(r"^(?P<label>.*?)\s?(?P<share>\d{1,3})\s?%$")
# Shares are printed as whole percentages: six of them can be off by a point each way in total.
_WHOLE = (97.5, 102.5)

# The picture's lettering loses its spaces ("SouthKorea") and an I can read as a 1 ("1-line").
_NAMES = {
    "euv": "EUV", "arfi": "ArFi", "arfdry": "ArF Dry", "krf": "KrF", "iline": "I-line", "1line": "I-line",
    # Older slides spell the immersion slice out over two lines, and either line can be the one read with its share.
    "arfimmersion": "ArFi", "immersion": "ArFi", "arf": "ArFi",
    "metrologyinspection": "Metrology & Inspection", "logic": "Logic", "memory": "Memory",
    "southkorea": "South Korea", "korea": "South Korea", "taiwan": "Taiwan", "china": "China", "usa": "USA", "japan": "Japan",
    "restofasia": "Rest of Asia", "emea": "EMEA", "europe": "Europe", "singapore": "Singapore",
    "restofworld": "Rest of World",
}
# What each pie can be split into. A share under any other name is a misread ("Koroa") and the pie is left out; a
# name that belongs to the pie beside it ("I-line" drifting into end-use) is not this pie's share.
_AXIS_NAMES = {
    "technology": {"EUV", "ArFi", "ArF Dry", "KrF", "I-line", "Metrology & Inspection"},
    "end-use": {"Logic", "Memory", "Foundry", "IDM"},
    "region": {"South Korea", "Taiwan", "China", "USA", "Japan", "Rest of Asia", "EMEA", "Europe", "Singapore", "Rest of World"},
}
# What the bars of units are named for: the lithography technologies, never a region or an end-use from the pies.
_UNIT_NAMES = {"EUV", "ArFi", "ArF Dry", "KrF", "I-line"}
_TITLES = {
    "technology": "technology", "enduse": "end-use", "regionshiptolocation": "region", "region": "region",
}


@dataclass
class Word:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2


@dataclass(frozen=True)
class PrintedLabel:
    """One numerical label printed on a chart: its text as printed ("17%"), the box it stands in (original picture
    pixels), the series it labels (the member's printed name) and the category it is for (the printed quarter), and the
    heading lines over the chart. Only printed labels are evidence: a value measured from a bar's height, a pixel
    position or an interpolation is never one."""
    text: str
    bbox: tuple[float, float, float, float]
    series: str
    category: str
    header: tuple[str, ...] = ()


@dataclass
class ChartBreakdown:
    """One pie: what it splits ("Net system sales"), by what ("technology"), for which quarter, and its shares."""
    subject: str
    axis: str
    fiscal_year: str
    fiscal_period: str
    shares: dict[str, float] = field(default_factory=dict)
    # Where each share is printed on the picture (by member name), for evidence; empty for a pie not read off a picture.
    labels: dict[str, "PrintedLabel"] = field(default_factory=dict, compare=False, repr=False)

    @property
    def exact(self) -> bool:
        """The shares add up to exactly 100, as every pie checked by eye does. One that is a point off may have lost
        or gained a slice, so it needs a second slide showing the same before it is believed."""
        return abs(sum(self.shares.values()) - 100) < 1e-9


@dataclass
class ChartUnits:
    """One bar chart of units sold by technology for a quarter ("Sales in lithography units")."""
    fiscal_year: str
    fiscal_period: str
    units: dict[str, int] = field(default_factory=dict)
    # A technology whose count the picture did not give up (a one-digit figure over a sliver of a bar): the caller
    # may fill it from the quarter's reported total, or leave the chart out.
    missing: str | None = None
    # Technologies whose count two readings of the picture agree on. A count read once may be a misread digit (an 8
    # taken for a 0), which a fill from the total would then hide.
    confirmed: frozenset[str] = frozenset()
    # Every technology under the bars, read or not (one reading's view, before readings are weighed).
    names: tuple[str, ...] = ()


def breakdown_slides(raw_html: str) -> list[tuple[str, str]]:
    """(image, title text) of each slide whose hidden text calls it a breakdown."""
    slides = []
    for source, text in _SLIDE.findall(raw_html or ""):
        text = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", text))).strip()
        if _BREAKDOWN.search(text):
            slides.append((source, text))
    return slides


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _name(label: str) -> str:
    known = _NAMES.get(_squash(label))
    if known:
        return known
    # Unknown lettering: put back the spaces lost before capitals ("NorthAmerica").
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", label).replace("&", " & ").replace("  ", " ").strip()


def read_breakdowns(words: list[Word]) -> list[ChartBreakdown]:
    """The pies of a breakdown slide. Columns come from the chart titles, rows from the quarter labels at the left;
    a share is a "Label NN%" (the label may sit on the line above, or wrap onto two)."""
    return [chart for chart in _read(words) if isinstance(chart, ChartBreakdown)]


def read_units(words: list[Word], *details: list[Word] | None) -> list[ChartUnits]:
    """The slide's bar charts of units sold: each bar's count stands over it and its technology under it. `details`
    are closer readings of the bar chart alone (see `unit_region`), which older slides need: their counts are small
    and grey, and a reading of the whole slide loses some.

    No single reading is trusted. Each bar takes the count most readings give it; where readings disagree with no
    majority the bar counts as unread. `confirmed` names the bars at least two readings agree on."""
    readings = [None, *[detail for detail in details if detail is not None]]
    seen: dict[tuple[str, str], list[dict[str, int]]] = {}
    labels: dict[tuple[str, str], list[str]] = {}
    for reading in readings:
        for chart in _read(words, reading, partial=True):
            if not isinstance(chart, ChartUnits):
                continue
            quarter = (chart.fiscal_year, chart.fiscal_period)
            seen.setdefault(quarter, []).append(chart.units)
            for name in chart.names:
                if name not in labels.setdefault(quarter, []):
                    labels[quarter].append(name)
    charts: list[ChartUnits] = []
    for quarter, reads in seen.items():
        names = labels[quarter]
        if not names:
            continue
        units: dict[str, int] = {}
        confirmed: set[str] = set()
        for name in names:
            counts = [read[name] for read in reads if name in read]
            if not counts:
                continue
            top = max(set(counts), key=counts.count)
            agreeing = counts.count(top)
            if agreeing * 2 <= len(counts) and len(set(counts)) > 1:
                continue  # readings disagree with no majority: unread
            units[name] = top
            if agreeing >= 2:
                confirmed.add(name)
        unread = [name for name in names if name not in units]
        if len(unread) > 1 or len(names) < 3:
            continue
        ordered = {name: units[name] for name in names if name in units}
        charts.append(ChartUnits(quarter[0], quarter[1], ordered, unread[0] if unread else None, frozenset(confirmed)))
    return charts


def _unit_header(words: list[Word]) -> Word | None:
    # The bar chart's heading stands level with the pie titles on newer slides and lower on older ones.
    return next((word for word in words if _squash(word.text).startswith("salesinlithography")), None)


def unit_region(words: list[Word]) -> tuple[int, int] | None:
    """Where the bar chart of units stands on the slide: the (left, top) of the part to read again, enlarged."""
    header = _unit_header(words)
    return None if header is None else (max(0, int(header.x0 - 70)), int(header.y1 + 4))


def _read(words: list[Word], detail: list[Word] | None = None, partial: bool = False) -> list[ChartBreakdown | ChartUnits]:
    # The picture's lettering can lose its spaces ("Net systemsalesbreakdown"), so no word boundary is asked for.
    title = next((word for word in sorted(words, key=lambda item: item.y0) if "breakdown" in word.text.lower()), None)
    quarters = sorted((word for word in words if _QUARTER.match(word.text.replace(" ", ""))), key=lambda item: item.cy)
    if title is None or not quarters:
        return []
    subject = re.sub(r"\s*breakdown.*$", "", title.text, flags=re.I).strip() or "Sales"
    subject = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", subject)
    subject = "Net system sales" if _squash(subject) == "netsystemsales" else subject
    first_row = min(word.y0 for word in quarters)
    titles = sorted((word for word in words if _squash(word.text) in _TITLES and title.y1 < word.cy < first_row + 5),
                    key=lambda item: item.cx)
    if not titles:
        return []
    # A column runs from halfway to the chart on its left to halfway to the next title of any kind on its right.
    band = sum(word.cy for word in titles) / len(titles)
    headers = sorted((word for word in words if abs(word.cy - band) <= 14 and word.x0 > quarters[0].x1),
                     key=lambda item: item.cx)
    edges = [(left.x1 + right.x0) / 2 for left, right in zip(headers, headers[1:])]
    bounds = {id(header): (edges[index - 1] if index else quarters[0].x1, edges[index] if index < len(edges) else float("inf"))
              for index, header in enumerate(headers)}
    row_edges = [(upper.cy + lower.cy) / 2 for upper, lower in zip(quarters, quarters[1:])]
    charts: list[ChartBreakdown | ChartUnits] = []
    unit_header = _unit_header(words)
    for row, quarter in enumerate(quarters):
        top = titles[0].y1 if row == 0 else row_edges[row - 1]
        bottom = row_edges[row] if row < len(row_edges) else float("inf")
        period = _QUARTER.match(quarter.text.replace(" ", ""))
        for header in titles:
            left, right = bounds[id(header)]
            cell = [word for word in words if left <= word.cx < right and top <= word.cy < bottom and word is not header]
            axis = _TITLES[_squash(header.text)]
            others = set().union(*(names for other, names in _AXIS_NAMES.items() if other != axis))
            reads = {name: read for name, read in _share_reads(cell).items() if name not in others}
            shares = {name: read[0] for name, read in reads.items()}
            if any(name not in _AXIS_NAMES[axis] for name in shares):
                continue
            if len(shares) >= 2 and _WHOLE[0] <= sum(shares.values()) <= _WHOLE[1]:
                year = period.group(2) if len(period.group(2)) == 4 else f"20{period.group(2)}"
                heading = (title.text.strip(), header.text.strip())
                labels = {name: PrintedLabel(read[1].text[read[2]:].strip(), _tail_box(read[1], read[2]), read[3],
                                             quarter.text.strip(), heading) for name, read in reads.items()}
                charts.append(ChartBreakdown(subject, _TITLES[_squash(header.text)], year, f"Q{period.group(1)}", shares, labels))

    if unit_header is not None:
        # Bars stand lower than the pies beside them, so their rows are told by the lines of technology names under
        # them, top to bottom, one line per quarter.
        # The bars stand under their heading, a little wider than it; the region pie's labels to the left are not bars.
        left, right = unit_header.x0 - 70, unit_header.x1 + 70
        column = [word for word in (detail if detail is not None else words)
                  if left <= word.cx < right and word.cy > unit_header.y1 + 30]
        column = [part for word in column for part in _split_names(word)]
        baselines: list[float] = []
        for word in sorted((word for word in column if _NAMES.get(_squash(word.text)) in _UNIT_NAMES), key=lambda item: item.cy):
            if not baselines or word.cy - baselines[-1] > 40:
                baselines.append(word.cy)
        if len(baselines) == len(quarters):
            for row, (quarter, baseline) in enumerate(zip(quarters, baselines)):
                above = baselines[row - 1] + 12 if row else unit_header.y1 + 30
                cell = [word for word in column if above <= word.cy <= baseline + 12]
                period = _QUARTER.match(quarter.text.replace(" ", ""))
                year = period.group(2) if len(period.group(2)) == 4 else f"20{period.group(2)}"
                if partial:
                    # Every bar this reading gave, however few: the readings are weighed against each other later.
                    units, names = _unit_counts(cell)
                    if names:
                        charts.append(ChartUnits(year, f"Q{period.group(1)}", units,
                                                 next((name for name in names if name not in units), None),
                                                 names=tuple(names)))
                    continue
                units, missing = _units(cell)
                if units:
                    charts.append(ChartUnits(year, f"Q{period.group(1)}", units, missing))
    return charts


def _shares(cell: list[Word]) -> dict[str, float]:
    return {name: read[0] for name, read in _share_reads(cell).items()}


def _tail_box(word: Word, start: int) -> tuple[float, float, float, float]:
    """The part of a word's box that its characters from `start` on stand over (a share glued to its label: "ArFDry4%")."""
    width = (word.x1 - word.x0) / max(1, len(word.text))
    return word.x0 + start * width, word.y0, word.x1, word.y1


def _share_reads(cell: list[Word]) -> dict[str, tuple[float, Word, int, str]]:
    """Each share of a pie's cell by member name: (the share, the word that holds it, where the share starts in that
    word's text, the member's label as printed)."""
    shares: dict[str, tuple[float, Word, int, str]] = {}
    used: set[int] = set()
    for word in sorted(cell, key=lambda item: (item.y0, item.x0)):
        match = _SHARE.match(word.text.strip())
        if not match:
            continue
        label = match.group("label").strip()
        # The line above belongs to this share when it stands right over it: the whole label ("China" over "14%") or
        # its first half ("Metrology &" over "Inspection 3%").
        above = [other for other in cell if id(other) not in used and other is not word and not _SHARE.match(other.text.strip())
                 and -8 <= word.y0 - other.y1 <= 0.9 * (word.y1 - word.y0) + 6
                 and abs(other.x0 - word.x0) <= 14 and not re.fullmatch(r"[\d.,]+", other.text.strip())]
        if above and (not label or above[-1].text.rstrip().endswith("&")):
            upper = max(above, key=lambda item: item.y1)
            used.add(id(upper))
            label = f"{upper.text.strip()} {label}".strip()
        if not label:
            continue
        shares[_name(label)] = (float(match.group("share")), word, match.start("share") + len(word.text) - len(word.text.lstrip()),
                                label)
    return shares


_UNIT_NAME = re.compile(r"arf\s?dry|arfi|euv|krf|[i1]-?line", re.I)


def _split_names(word: Word) -> list[Word]:
    """Technology names that run together under narrow bars ("ArFi ArFdry KrF" read as one word) taken apart again,
    each given its share of the word's width."""
    names = list(_UNIT_NAME.finditer(word.text))
    if len(names) < 2 or _UNIT_NAME.sub("", word.text).strip():
        return [word]
    width = (word.x1 - word.x0) / max(1, len(word.text))
    return [Word(word.x0 + match.start() * width, word.y0, word.x0 + match.end() * width, word.y1, match.group(0))
            for match in names]


def _unit_counts(cell: list[Word]) -> tuple[dict[str, int], list[str]]:
    """Bars read bottom-up: the technologies stand on one line under the bars, and each bar's count is the number
    nearest above its own label. Returns the counts read and every technology on the line."""
    labels = [word for word in cell if _NAMES.get(_squash(word.text)) in _UNIT_NAMES]
    if len(labels) < 3:
        return {}, []
    baseline = max(word.cy for word in labels)
    labels = sorted((word for word in labels if abs(word.cy - baseline) <= 10), key=lambda item: item.cx)
    numbers = [word for word in cell if re.fullmatch(r"\d{1,4}", word.text.strip()) and word.cy < baseline - 10]
    units: dict[str, int] = {}
    taken: set[int] = set()
    for label in labels:
        width = max(30.0, label.x1 - label.x0)
        over = [number for number in numbers if id(number) not in taken and abs(number.cx - label.cx) <= 0.6 * width]
        if not over:
            continue
        count = max(over, key=lambda item: item.cy)  # the lowest number over the label is the bar's own
        taken.add(id(count))
        units[_name(label.text)] = int(count.text.strip())
    if len(taken) != len(numbers):
        return {}, []  # a number that belongs to no bar: this reading is not to be trusted
    return units, [_name(label.text) for label in labels]


def _units(cell: list[Word]) -> tuple[dict[str, int], str | None]:
    """One reading's bars; at most one technology may be left without a count (named as missing)."""
    units, names = _unit_counts(cell)
    missing = [name for name in names if name not in units]
    if not names or len(missing) > 1:
        return {}, None
    return units, (missing[0] if missing else None)


def ocr_words(image: bytes, region: tuple[int, int] | None = None, scale: int = 3) -> list[Word]:
    """The words of a picture with their boxes, by a local OCR model. With `region` (left, top), only the picture
    from there on is read, enlarged and with its contrast stretched, which brings out small grey figures; the boxes
    come back in the whole picture's coordinates."""
    source: object = image
    left = top = 0
    factor = 1
    if region is not None:
        import io

        import numpy
        from PIL import Image, ImageOps

        left, top = region
        factor = scale
        picture = Image.open(io.BytesIO(image)).convert("RGB")
        part = picture.crop((left, top, picture.width, picture.height))
        part = part.resize((part.width * factor, part.height * factor), Image.LANCZOS)
        source = numpy.array(ImageOps.autocontrast(ImageOps.grayscale(part), cutoff=2).convert("RGB"))
    words = []
    for box, text, _score in recognize(source):
        xs, ys = [point[0] / factor + left for point in box], [point[1] / factor + top for point in box]
        words.append(Word(min(xs), min(ys), max(xs), max(ys), str(text)))
    return words


# A slide given over to one pie of one quarter, titled in its hidden text ("3Q26 Revenue by Platform", TSMC): the pie
# stands on the left, a chart of growth rates or amounts on the right.
_TITLED_PIE = re.compile(r"\b([1-4])Q(\d{2})\s+Revenue\s+by\s+(Platform|Technology)\b", re.I)
_PURE_SHARE = re.compile(r"^(\d{1,3})\s?%$")
# The lettering of a platform pie, as the OCR reads it ("IoT" can come back as "loT" or "101").
_PLATFORM_NAMES = {
    "hpc": "High Performance Computing", "smartphone": "Smartphone", "iot": "Internet of Things", "lot": "Internet of Things",
    "101": "Internet of Things", "1ot": "Internet of Things", "automotive": "Automotive",
    "dce": "Digital Consumer Electronics", "others": "Others", "other": "Others",
}


def titled_pie_slides(raw_html: str) -> list[tuple[str, str, str, str]]:
    """(image, axis, fiscal year, fiscal period) of each slide whose hidden title names one quarter's pie."""
    slides = []
    for source, text in _SLIDE.findall(raw_html or ""):
        text = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", text))).strip()
        match = _TITLED_PIE.search(text)
        if match:
            slides.append((source, match.group(3).lower(), f"20{match.group(2)}", f"Q{match.group(1)}"))
    return slides


# A technology pie's lettering (TSMC): its names as the company's reports title the series, "16/20nm" under 16nm (20nm
# is a tenth of a point of wafer revenue). Labels stand close together, so the OCR runs some into one word
# ("40/45nm4%", "65nm 0.13um") and splits "90nm-" from "0.13um" over two lines.
_TECHNOLOGY_NAMES = {
    "2nm": "2nm", "3nm": "3nm", "5nm": "5nm", "7nm": "7nm", "1620nm": "16nm", "28nm": "28nm", "4045nm": "40/45nm",
    "65nm": "65nm", "90nm013um": "90nm-0.13 Micron", "015um": "0.15 Micron and Above",
}
_TECHNOLOGY_TOKEN = re.compile(r"≥?\s?0\.15\s?um|90\s?nm\s?-|0\.13\s?um|\d{2}/\d{2}\s?nm|\d{1,2}\s?nm|\d{1,3}\s?%")


def _technology_words(words: list[Word]) -> list[Word]:
    """The words of a technology pie taken apart into its names and shares, each given its share of the word's width,
    with "90nm-" joined to the "0.13um" under it."""
    parts: list[Word] = []
    for word in words:
        text = word.text.strip()
        tokens = list(_TECHNOLOGY_TOKEN.finditer(text))
        if not tokens or _TECHNOLOGY_TOKEN.sub("", text).strip():
            continue
        width = (word.x1 - word.x0) / max(1, len(text))
        parts.extend(Word(word.x0 + token.start() * width, word.y0, word.x0 + token.end() * width, word.y1, token.group(0))
                     for token in tokens)
    joined: list[Word] = []
    for part in parts:
        if _squash(part.text) == "013um":
            head = next((other for other in parts if _squash(other.text) == "90nm" and -6 <= part.y0 - other.y1 <= 12
                         and abs(other.cx - part.cx) <= 40), None)
            if head is not None:
                joined.append(Word(min(head.x0, part.x0), head.y0, max(head.x1, part.x1), part.y1, "90nm-0.13um"))
            continue
        if _squash(part.text) != "90nm":
            joined.append(part)
    return joined


def read_titled_pie(words: list[Word], axis: str, fiscal_year: str, fiscal_period: str, category: str = "",
                    heading: tuple[str, ...] = ()) -> ChartBreakdown | None:
    """The pie on the left half of a titled slide: each share ("21%") under its label ("Smartphone"). Every member
    must be found once, and the shares must add up to a whole (rounded to points, 99 to 101). `category` and `heading`
    are the period and title lines the slide prints (the picture carries no period of its own: the slide's hidden title
    does); without them the shares' labels have no category and make partial evidence only."""
    if axis not in ("platform", "technology") or not words:
        return None
    middle = max(word.x1 for word in words) / 2
    left = [word for word in words if word.cx < middle]
    known = _PLATFORM_NAMES if axis == "platform" else _TECHNOLOGY_NAMES
    if axis == "technology":
        left = _technology_words(left)
    labels = [word for word in left if known.get(_squash(word.text))]
    shares: dict[str, float] = {}
    printed: dict[str, PrintedLabel] = {}
    taken: set[int] = set()
    for share in sorted((word for word in left if _PURE_SHARE.match(word.text.strip())), key=lambda item: item.cy):
        # The label stands right over its share, their centres close.
        above = [label for label in labels if id(label) not in taken and -8 <= share.y0 - label.y1 <= 26
                 and abs(label.cx - share.cx) <= max(45.0, (label.x1 - label.x0) / 2)]
        if not above:
            return None
        label = min(above, key=lambda item: (share.y0 - item.y1) + abs(item.cx - share.cx) / 4)
        taken.add(id(label))
        name = known[_squash(label.text)]
        if name in shares:
            return None
        shares[name] = float(_PURE_SHARE.match(share.text.strip()).group(1))
        printed[name] = PrintedLabel(share.text.strip(), (share.x0, share.y0, share.x1, share.y1), label.text.strip(), category,
                                    heading)
    if set(shares) != set(known.values()) or not 99 <= sum(shares.values()) <= 101:
        return None
    return ChartBreakdown("Net revenue" if axis == "platform" else "Wafer revenue", axis, fiscal_year, fiscal_period, shares,
                          printed)


_SIGNED_SHARE = re.compile(r"^([+\-−–])\s?(\d{1,3}(?:\.\d)?)\s?%$")
_PLATFORM_RUN = re.compile(r"hpc|smartphone|iot|lot|1ot|101|automotive|dce|others?")


def read_growth_rates(words: list[Word]) -> dict[str, float] | None:
    """The quarter-on-quarter growth chart beside a platform pie ("+22%" over HPC, "-12%" under DCE): one signed rate per
    platform, matched left to right with the platform names along the chart (names that run together, as in
    "HPC SmartphoneloTAutomotive", are taken apart). Every platform must have exactly one rate."""
    if not words:
        return None
    middle = max(word.x1 for word in words) / 2
    right = [word for word in words if word.cx >= middle]
    rates = sorted((word for word in right if _SIGNED_SHARE.match(word.text.strip())), key=lambda item: item.cx)
    names: list[tuple[float, str]] = []
    for word in right:
        text = _squash(word.text)
        if _SIGNED_SHARE.match(word.text.strip()) or "growth" in text:
            continue
        width = (word.x1 - word.x0) / max(1, len(text))
        for match in _PLATFORM_RUN.finditer(text):
            names.append((word.x0 + (match.start() + match.end()) / 2 * width, _PLATFORM_NAMES[match.group(0)]))
    names.sort()
    if len(rates) != len(names) or {name for _x, name in names} != set(_PLATFORM_NAMES.values()) or len(names) != 6:
        return None
    growth: dict[str, float] = {}
    for rate, (_x, name) in zip(rates, names):
        sign, figure = _SIGNED_SHARE.match(rate.text.strip()).groups()
        growth[name] = float(figure) * (1 if sign == "+" else -1)
    return growth


# --- Evidence: a printed label is a `page` record (value_source = printed_label); nothing measured ever is. ---

CHART_READER = "chart-label"


class NotPrintedError(ValueError):
    """A value was offered as chart evidence that is no printed label."""


def measured_value_evidence(*_args, **_kwargs):
    """A value measured from a bar's height, a pixel position or an interpolation is never evidence (contract v2, `page`):
    always refused. A chart's amount is only ever a printed label, or worked out by a derivation from printed ones."""
    raise NotPrintedError("a value measured from bars, pixel positions or interpolation is never evidence")


def chart_label_evidence(source: PageSource, label: PrintedLabel, *, reader_version: str,
                         image_size: tuple[int, int] | None = None, pdf_page=None, unit_text: str | None = None,
                         scale_text: str | None = None, crop: dict | None = None) -> Evidence | None:
    """The evidence of one printed chart label, in a picture (`image_size`, boxes in its pixels, `crop` the crop and enlargement
    the words were read from, default none) or on a native PDF page (`pdf_page`, a `documents.pdf_pages.PdfPage`, boxes
    in its stored space). None when the label is no printed number or the printed text is not found again at its box in
    the document's bytes: a value that cannot be reopened as printed text is not a label. The record is `reproducible`
    when it reopens and the series, category and registration are all there, else `partial`. One OCR family reads a
    chart (the local model), which is all a printed label needs: no agreement is claimed."""
    if (image_size is None) == (pdf_page is None):
        raise ValueError("a chart label is in one picture or on one PDF page")
    if not any(char.isdigit() for char in label.text) or label.text.strip() != label.text:
        raise NotPrintedError(f"{label.text!r} is not a printed number")
    if pdf_page is not None:
        from ..documents.pdf_pages import FAMILY, library_version

        width, height = pdf_page.width, pdf_page.height
        box = (max(0.0, label.bbox[0]), max(0.0, label.bbox[1]), min(width, label.bbox[2]), min(height, label.bbox[3]))
        place = {"page": pdf_page.number, "space": "pdf_points", "origin": "bottom_left", "rotation": pdf_page.rotation}
        families, models = ((FAMILY, ()),), ()
        config = {"reader": CHART_READER, "source": "pdf text layer", "library": library_version()}
        size = {"width": width, "height": height}
    else:
        from pathlib import PurePosixPath

        width, height = image_size
        box = (max(0.0, label.bbox[0]), max(0.0, label.bbox[1]), min(float(width), label.bbox[2]), min(float(height), label.bbox[3]))
        place = {"image": PurePosixPath(source.document.split("?")[0]).name, "space": "image_pixels", "origin": "top_left",
                 "rotation": 0}
        version, hashes = local_ocr.versions()
        families, models = ((local_ocr.FAMILY, ()),), (ModelRef(local_ocr.FAMILY, local_ocr.revision(), "read"),)
        config = {"reader": CHART_READER, "source": "local ocr words", "rapidocr": {"package": local_ocr.PACKAGE, "version": version,
                  "models": hashes}, "reopen": {"pad_px": 4, "scale": 3, "autocontrast_cutoff": 2}}
        size = {"width": width, "height": height}
    locator = PageLocator(
        page_size=size, bbox=tuple(round(v, 3) for v in box), label={"series": label.series, "category": label.category},
        value_source="printed_label", readers=tuple(PageReader(CHART_READER, reader_version, family) for family, _ in families),
        crop=crop, column_header=tuple(label.header), **place)
    return page_evidence(source, locator, label.text, reader=CHART_READER, reader_version=reader_version, config=config,
                         models=models, unit_text=unit_text, scale_text=scale_text, require_printed=True)


@dataclass(frozen=True)
class AmountFromShare:
    """An amount a chart gives only as a printed share of a printed total. It has NO page evidence of its own: the readings
    are the share (a printed label) and the total (another printed reading: a table cell, a sentence or a label), and
    the amount is worked out by the `share_of_total` derivation, which the derivation lane builds from these two inputs
    (names `share` and `total`, share in percent: amount = total x share / 100)."""
    name: str                       # the member ("EUV")
    share: Evidence                 # page evidence of the printed share, value_source printed_label
    total: Evidence | None          # evidence of the printed total, None while the total's reading is not yet evidence
    rule: str = "share_of_total"
    inputs: tuple[str, ...] = ("share", "total")

    @property
    def evidence(self) -> None:
        """Never: the amount is derived, not printed."""
        return None


def amounts_from_shares(pie: ChartBreakdown, shares: dict[str, Evidence], total: Evidence | None) -> list[AmountFromShare]:
    """One `AmountFromShare` per member whose share has page evidence (`shares`, by member name), against the pie's printed
    total. Members without evidence are left out, never given an amount."""
    for name, evidence in shares.items():
        if evidence.kind != "page" or evidence.locator.value_source != "printed_label":
            raise NotPrintedError(f"the share of {name} is not a printed label")
    return [AmountFromShare(name, shares[name], total) for name in pie.shares if name in shares]
