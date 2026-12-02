"""PaddleOCR adapter (PP-OCRv5 mobile models: small enough for an 8 GB CPU machine)."""
from __future__ import annotations

import os

import cv2
import numpy as np

from ..models import PageOCR, Word
from .base import EngineUnavailable, OCREngine


class PaddleEngine(OCREngine):
    name = "paddleocr"

    def __init__(self, det: str = "PP-OCRv5_mobile_det", rec: str = "PP-OCRv5_mobile_rec"):
        os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
        try:
            from paddleocr import PaddleOCR
        except Exception as e:  # not installed / wrong Python
            raise EngineUnavailable(f"paddleocr not importable: {e}") from e
        self._ocr = PaddleOCR(
            text_detection_model_name=det, text_recognition_model_name=rec,
            use_doc_orientation_classify=False, use_doc_unwarping=False,
            use_textline_orientation=False,
            enable_mkldnn=False,              # oneDNN crashes on this model with paddlepaddle 3.3 (CPU)
            text_det_limit_side_len=1920, text_det_limit_type="max",   # full 300 dpi pages are needlessly slow
            text_recognition_batch_size=16)

    def read(self, image: np.ndarray, page: int) -> PageOCR:
        img = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR) if image.ndim == 2 else image
        res = self._ocr.predict(img)[0]
        words: list[Word] = []
        for text, score, poly in zip(res["rec_texts"], res["rec_scores"], res["rec_polys"]):
            if not text.strip():
                continue
            p = np.asarray(poly, dtype=float)
            x0, y0, x1, y1 = p[:, 0].min(), p[:, 1].min(), p[:, 0].max(), p[:, 1].max()
            words.extend(_split(text, float(x0), float(y0), float(x1), float(y1), float(score)))
        return PageOCR(self.name, page, image.shape[1], image.shape[0], words)


def _split(text: str, x0: float, y0: float, x1: float, y1: float, conf: float) -> list[Word]:
    """PaddleOCR returns whole text lines. Split them into words, sharing the box width in
    proportion to character positions, so column assignment works the same for all engines."""
    if " " not in text.strip():
        return [Word(text.strip(), x0, y0, x1, y1, conf)]
    n = max(len(text), 1)
    out: list[Word] = []
    pos = 0
    for part in text.split(" "):
        if part:
            out.append(Word(part, x0 + (x1 - x0) * pos / n, y0, x0 + (x1 - x0) * (pos + len(part)) / n, y1, conf))
        pos += len(part) + 1
    return out
