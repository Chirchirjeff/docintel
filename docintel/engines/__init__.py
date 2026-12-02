"""Engine registry. Add a new engine by writing an adapter and listing it here."""
from __future__ import annotations

from .base import EngineUnavailable, OCREngine


def _tesseract() -> OCREngine:
    from .tesseract import TesseractEngine
    return TesseractEngine()


def _tesseract_nolines() -> OCREngine:
    from .tesseract import TesseractNoLinesEngine
    return TesseractNoLinesEngine()


def _paddle() -> OCREngine:
    from .paddle import PaddleEngine
    return PaddleEngine()


def _cloud() -> OCREngine:
    from .cloud import CloudVisionEngine
    return CloudVisionEngine()


REGISTRY = {"paddleocr": _paddle, "tesseract": _tesseract, "tesseract_nolines": _tesseract_nolines, "cloud": _cloud}
# "pdf_text_layer" is not an engine we run: it is read from the PDF during ingestion.


def load(names: list[str]) -> tuple[list[OCREngine], dict[str, str]]:
    """Start the requested engines; return those that work plus the reasons others did not."""
    ok: list[OCREngine] = []
    skipped: dict[str, str] = {}
    for n in names:
        if n not in REGISTRY:
            skipped[n] = "unknown engine"
            continue
        try:
            ok.append(REGISTRY[n]())
        except EngineUnavailable as e:
            skipped[n] = str(e)
    return ok, skipped
