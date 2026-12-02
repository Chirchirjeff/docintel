"""Turn uploads (PDF / JPG / PNG / TIFF) into page images. Originals are never modified."""
from __future__ import annotations

from pathlib import Path
from typing import Iterator

import numpy as np
from PIL import Image, ImageSequence

from .models import PageOCR, Word

PDF_EXT = {".pdf"}
IMG_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp"}
SUPPORTED = PDF_EXT | IMG_EXT
DPI = 300


def page_count(path: Path) -> int:
    if path.suffix.lower() in PDF_EXT:
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(str(path))
        try:
            return len(pdf)
        finally:
            pdf.close()
    with Image.open(path) as im:
        return getattr(im, "n_frames", 1)


def iter_pages(path: Path, dpi: int = DPI) -> Iterator[tuple[int, np.ndarray, PageOCR | None]]:
    """Yield (page_number, RGB image, existing text layer or None), one page at a time
    so large documents never sit in memory all at once."""
    ext = path.suffix.lower()
    if ext not in SUPPORTED:
        raise ValueError(f"Unsupported file type: {ext}")
    if ext in PDF_EXT:
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(str(path))
        try:
            for i in range(len(pdf)):
                page = pdf[i]
                scale = dpi / 72
                img = page.render(scale=scale).to_pil().convert("RGB")
                arr = np.asarray(img)
                layer = _text_layer(page, i + 1, scale, arr.shape[1], arr.shape[0])
                page.close()
                yield i + 1, arr, layer
        finally:
            pdf.close()
    else:
        with Image.open(path) as im:
            for i, frame in enumerate(ImageSequence.Iterator(im)):
                yield i + 1, np.asarray(frame.convert("RGB")), None


def _text_layer(page, page_no: int, scale: float, width: int, height: int) -> PageOCR | None:
    """Read the words of a text layer already inside the PDF (e.g. left by a previous OCR
    run). It is used only as one more independent reading, never trusted on its own."""
    tp = page.get_textpage()
    try:
        n = tp.count_chars()
        if n < 20:
            return None
        page_h = page.get_height()
        words: list[Word] = []
        cur: list[tuple[str, float, float, float, float]] = []

        def close() -> None:
            if cur:
                words.append(Word("".join(c[0] for c in cur),
                                  min(c[1] for c in cur), min(c[2] for c in cur),
                                  max(c[3] for c in cur), max(c[4] for c in cur), 1.0))
                cur.clear()

        text = tp.get_text_range(0, n)
        if len(text) != n:      # surrogate pairs etc.: fall back to per-char reads
            text = "".join(tp.get_text_range(i, 1) or " " for i in range(n))
        for i in range(n):
            ch = text[i]
            if ch.isspace() or ch in "￾\x00":
                close()
                continue
            l, b, r, t = tp.get_charbox(i)
            x0, x1 = l * scale, r * scale
            y0, y1 = (page_h - t) * scale, (page_h - b) * scale
            if cur:
                # Punctuation glyphs are tiny: measure against the tallest glyph of the word.
                ph = max(max(c[4] - c[2] for c in cur), y1 - y0, 1.0)
                top, bottom = min(c[2] for c in cur), max(c[4] for c in cur)
                if x0 - cur[-1][3] > 0.45 * ph or y0 > bottom or y1 < top:
                    close()
            cur.append((ch, x0, y0, x1, y1))
        close()
        return PageOCR("pdf_text_layer", page_no, width, height, words) if words else None
    finally:
        tp.close()
