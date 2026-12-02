"""Tesseract adapter. Calls the `tesseract` binary directly (no extra Python package)."""
from __future__ import annotations

import csv
import io
import shutil
import subprocess

import cv2
import numpy as np

from ..models import PageOCR, Word
from .base import EngineUnavailable, OCREngine


class TesseractEngine(OCREngine):
    name = "tesseract"

    def __init__(self, lang: str = "eng", psm: int = 6):
        if not shutil.which("tesseract"):
            raise EngineUnavailable("tesseract binary not found (apt install tesseract-ocr)")
        self.lang, self.psm = lang, psm

    def read(self, image: np.ndarray, page: int) -> PageOCR:
        ok, buf = cv2.imencode(".png", image)
        if not ok:
            raise RuntimeError("could not encode page image")
        out = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", self.lang, "--psm", str(self.psm),
             "--dpi", "300", "-c", "preserve_interword_spaces=1", "tsv"],
            input=buf.tobytes(), capture_output=True, check=True).stdout.decode("utf-8", "replace")
        words: list[Word] = []
        for row in csv.DictReader(io.StringIO(out), delimiter="\t", quoting=csv.QUOTE_NONE):
            if row.get("level") != "5":
                continue
            text = (row.get("text") or "").strip()
            if not text:
                continue
            x, y, w, h = (float(row[k]) for k in ("left", "top", "width", "height"))
            words.append(Word(text, x, y, x + w, y + h, max(float(row["conf"]), 0.0) / 100))
        return PageOCR(self.name, page, image.shape[1], image.shape[0], words)


class TesseractNoLinesEngine(TesseractEngine):
    """A second look with pen strike-throughs and ruled lines erased first. Crossed-out rows
    are where plain OCR fails most; this gives the vote another independent reading of them."""
    name = "tesseract_nolines"

    def read(self, image: np.ndarray, page: int) -> PageOCR:
        from ..preprocess import remove_long_lines
        ocr = super().read(remove_long_lines(image), page)
        ocr.engine = self.name
        return ocr
