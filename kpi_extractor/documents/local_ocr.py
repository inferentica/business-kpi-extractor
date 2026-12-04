"""The local OCR model (RapidOCR) every page reader shares: one lazily loaded engine, and the facts that name it in
evidence (package version, model file hashes), read from the installed files with no network.

Heavy: `rapidocr_onnxruntime` and its models load on the first reading only; the base install and the default test run
never import it unless a test reads an image."""
from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.util
import io
from functools import lru_cache
from pathlib import Path

PACKAGE = "rapidocr-onnxruntime"
FAMILY = "rapidocr"

_ENGINE = None


def engine():
    global _ENGINE
    if _ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR  # heavy; loaded only when a picture is read

        _ENGINE = RapidOCR()
    return _ENGINE


def recognize(source) -> list:
    """RapidOCR's raw reading of a picture (bytes, path or array): [[4 corner points], text, score] per text line."""
    result, _ = engine()(source)
    return result or []


@lru_cache(maxsize=1)
def versions() -> tuple[str, dict[str, str]]:
    """The installed package's version and the SHA-256 of each model file it ships (detection, recognition,
    classification), so an evidence record names the exact weights. Offline: read from the installed files."""
    version = importlib.metadata.version(PACKAGE)
    models = Path(importlib.util.find_spec("rapidocr_onnxruntime").origin).parent / "models"  # type: ignore[union-attr]
    hashes = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(models.glob("*.onnx"))}
    return version, hashes


def revision() -> str:
    """One string naming the package version and every model file hash, for a model reference's `revision`."""
    version, hashes = versions()
    return f"{version}+" + ",".join(f"{name}:{digest}" for name, digest in hashes.items())


def read_region(image: bytes, bbox: tuple[float, float, float, float], pad: float = 4.0,
                scale: int = 3) -> list[tuple[float, float, float, float, str]]:
    """The words inside a region of a picture, read again on their own: the region (with `pad` pixels around it) is cut
    out, enlarged `scale` times, its contrast stretched and read; boxes come back in the whole picture's pixels."""
    import numpy
    from PIL import Image, ImageOps

    picture = Image.open(io.BytesIO(image)).convert("RGB")
    left, top = max(0, int(bbox[0] - pad)), max(0, int(bbox[1] - pad))
    right, bottom = min(picture.width, int(bbox[2] + pad + 0.999)), min(picture.height, int(bbox[3] + pad + 0.999))
    part = picture.crop((left, top, right, bottom))
    part = part.resize((max(1, part.width * scale), max(1, part.height * scale)), Image.LANCZOS)
    # White margin: the text detector misses text that touches the edge of a small picture.
    margin = 10 * scale
    framed = Image.new("RGB", (part.width + 2 * margin, part.height + 2 * margin), (255, 255, 255))
    framed.paste(ImageOps.autocontrast(ImageOps.grayscale(part), cutoff=2).convert("RGB"), (margin, margin))
    words = []
    for box, text, _score in recognize(numpy.array(framed)):
        xs, ys = [(point[0] - margin) / scale + left for point in box], [(point[1] - margin) / scale + top for point in box]
        words.append((min(xs), min(ys), max(xs), max(ys), str(text)))
    return words
