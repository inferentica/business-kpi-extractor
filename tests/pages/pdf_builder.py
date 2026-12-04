"""Tiny PDFs with a text layer for the page-evidence tests, written byte by byte (no PDF writer library needed).

Each text is drawn upright *as displayed*: on a page with /Rotate the text matrix turns it the other way, as a real
rotated page's does, so the text layer reads left to right in the viewer."""
from __future__ import annotations

# Where the text's baseline origin sits in the stored page, and which way it runs and rises, for each /Rotate.
_MATRIX = {0: (1, 0, 0, 1), 90: (0, 1, -1, 0), 180: (-1, 0, 0, -1), 270: (0, -1, 1, 0)}


def _escaped(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make_pdf(pages: list[dict]) -> bytes:
    """pages: [{"mediabox": [x0, y0, x1, y1], "rotate": 0|90|180|270, "cropbox": [...] | None,
    "texts": [(x, y, size, text), ...]}] with (x, y) in the stored page's space (points, origin bottom-left)."""
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    contents = []
    for page in pages:
        a, b, c, d = _MATRIX[page.get("rotate", 0)]
        body = "BT\n" + "".join(f"/F1 {size} Tf {a} {b} {c} {d} {x} {y} Tm ({_escaped(text)}) Tj\n"
                                for x, y, size, text in page["texts"]) + "ET"
        contents.append(add(f"<< /Length {len(body)} >>\nstream\n{body}\nendstream".encode()))
    pages_id = len(objects) + len(pages) + 1
    kids = []
    for page, content in zip(pages, contents):
        box = " ".join(str(v) for v in page["mediabox"])
        crop = f"/CropBox [{' '.join(str(v) for v in page['cropbox'])}]" if page.get("cropbox") else ""
        rotate = f"/Rotate {page['rotate']}" if page.get("rotate") else ""
        kids.append(add(f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [{box}] {crop} {rotate} /Contents {content} 0 R "
                        f"/Resources << /Font << /F1 {font} 0 R >> >> >>".encode()))
    add(f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>".encode())
    catalog = add(f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode())
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root {catalog} 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return bytes(out)


def expected_box(x: float, y: float, rotate: int, along: float = 40.03, below: float = 2.5, above: float = 9.5):
    """The stored-space box of a word whose baseline origin is (x, y): `along` its writing direction, `below` and
    `above` its baseline on the rising side (Helvetica 12 pt's measured extents in pdfplumber)."""
    return {
        0: (x, y - below, x + along, y + above),
        90: (x - above, y, x + below, y + along),
        180: (x - along, y - above, x, y + below),
        270: (x - below, y - along, x + above, y),
    }[rotate]


def stored_origin(rotate: int, xd: float, yd: float, width: float = 612, height: float = 792) -> tuple[float, float]:
    """Where a baseline origin shown at (xd, yd) (points from the shown page's bottom-left, as a viewer displays it) is in
    the stored page of `width` x `height` with this /Rotate."""
    return {0: (xd, yd), 90: (width - yd, xd), 180: (width - xd, height - yd), 270: (yd, height - xd)}[rotate]


def shown_texts(rotate: int, texts: list[tuple[float, float, float, str]]) -> list[tuple[float, float, float, str]]:
    """Texts given as shown (xd, yd, size, text) turned into the stored positions `make_pdf` takes."""
    return [(*stored_origin(rotate, x, y), size, text) for x, y, size, text in texts]
