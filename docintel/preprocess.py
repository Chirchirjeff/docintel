"""Image cleaning. Deliberately conservative: every step is optional and the original
page image is kept. Heavy binarisation is NOT a default because it destroys thin
strokes and hurts modern OCR models."""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass
class PreprocessConfig:
    deskew: bool = True
    remove_coloured_ink: bool = True    # pen notes / rubber stamps printed over black text
    remove_shadows: bool = True         # flatten uneven background
    denoise: bool = False
    sharpen: bool = False
    binarise: bool = False              # only useful for very faded pages
    max_skew_deg: float = 5.0

    @classmethod
    def preset(cls, name: str) -> "PreprocessConfig":
        if name == "none":
            return cls(False, False, False)
        if name == "light":
            return cls()
        if name == "strong":
            return cls(denoise=True, sharpen=True, binarise=True)
        raise ValueError(f"unknown preprocessing preset: {name}")


@dataclass
class Cleaned:
    image: np.ndarray        # grayscale, cleaned, deskewed: what OCR engines read
    colour: np.ndarray       # original colours, deskewed: what humans are shown
    ink_mask: np.ndarray     # 255 where coloured ink (pen/stamp) was found, deskewed
    angle: float             # degrees the page was rotated by
    steps: list[str]


def coloured_ink_mask(rgb: np.ndarray) -> np.ndarray:
    """Pen and stamp ink is coloured (blue/purple/red); laser print is neutral grey.
    Measured as the spread between the colour channels of each pixel."""
    hi = rgb.max(axis=2).astype(np.int16)
    lo = rgb.min(axis=2).astype(np.int16)
    mask = (((hi - lo) > 38) & (lo < 205)).astype(np.uint8) * 255
    return cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))


INK_SCALE = 4   # the ink mask is stored at 1/4 size


def ink_thumbnail(mask: np.ndarray) -> np.ndarray:
    small = cv2.resize(mask, (mask.shape[1] // INK_SCALE, mask.shape[0] // INK_SCALE), interpolation=cv2.INTER_AREA)
    return (small > 16).astype(np.uint8) * 255


def row_ink(thumb: np.ndarray, y0: float, y1: float) -> tuple[str, float]:
    """Describe hand-applied ink on one table row: ('', 0) | ('marks', share) | ('struck', share)
    | ('covered', share). share = widest unbroken stretch of ink as a fraction of page width."""
    h, w = thumb.shape
    a, b = max(int(y0 / INK_SCALE) - 1, 0), min(int(np.ceil(y1 / INK_SCALE)) + 1, h)
    band = thumb[a:b, int(0.05 * w):int(0.95 * w)] > 0
    if band.size == 0 or not band.any():
        return "", 0.0
    cols = band.any(axis=0)
    closed = cv2.morphologyEx(cols.astype(np.uint8)[None, :], cv2.MORPH_CLOSE, np.ones((1, 9), np.uint8))[0] > 0
    best = run = start = best_start = 0
    for i, v in enumerate(closed):
        if v:
            if run == 0:
                start = i
            run += 1
            if run > best:
                best, best_start = run, start
        else:
            run = 0
    # A strike-through is broken wherever it crosses printed text (those pixels are not
    # coloured), so measure how much of the row's width carries ink, not one unbroken run.
    share = max(best / w, float(cols.mean()))
    if share < 0.25:
        return ("marks", share) if cols.mean() > 0.01 else ("", share)
    thickness = band.sum() / max(int(cols.sum()), 1)
    return ("struck" if thickness <= 3.5 else "covered"), share


def estimate_skew(gray: np.ndarray, max_deg: float = 5.0) -> float:
    """Angle (degrees) that maximises the sharpness of the horizontal text-line profile."""
    small = cv2.resize(gray, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
    bw = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    h, w = bw.shape
    centre = (w / 2, h / 2)

    def score(angle: float) -> float:
        m = cv2.getRotationMatrix2D(centre, angle, 1.0)
        rot = cv2.warpAffine(bw, m, (w, h), flags=cv2.INTER_NEAREST)
        prof = rot.sum(axis=1, dtype=np.float64)
        return float(((prof[1:] - prof[:-1]) ** 2).sum())

    best, best_s = 0.0, score(0.0)
    for step, span in ((0.5, max_deg), (0.1, 0.5), (0.02, 0.1)):
        base = best
        for a in np.arange(base - span, base + span + 1e-9, step):
            s = score(float(a))
            if s > best_s:
                best, best_s = float(a), s
    return best


def rotate(img: np.ndarray, angle: float, border: int = 255, interp: int = cv2.INTER_CUBIC) -> np.ndarray:
    if abs(angle) < 0.03:
        return img
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    val = (border,) * (img.shape[2] if img.ndim == 3 else 1)
    return cv2.warpAffine(img, m, (w, h), flags=interp, borderMode=cv2.BORDER_CONSTANT, borderValue=val)


def clean(rgb: np.ndarray, cfg: PreprocessConfig | None = None) -> Cleaned:
    cfg = cfg or PreprocessConfig()
    steps: list[str] = []
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    angle = 0.0
    if cfg.deskew:
        angle = estimate_skew(gray, cfg.max_skew_deg)
        if abs(angle) >= 0.03:
            steps.append(f"deskew {angle:+.2f} deg")
    colour = rotate(rgb, angle)
    gray = rotate(gray, angle)

    is_colour = bool(np.abs(rgb[..., 0].astype(np.int16) - rgb[..., 2]).max() > 40)
    ink = coloured_ink_mask(colour) if is_colour else np.zeros(gray.shape, np.uint8)
    if cfg.remove_coloured_ink and ink.any():
        # Erase the ink and its pale halo, but never dark neutral pixels: those are printed
        # characters that the pen line or stamp happens to cross.
        grown = cv2.dilate(ink, np.ones((5, 5), np.uint8)) > 0
        spread = colour.max(axis=2).astype(np.int16) - colour.min(axis=2).astype(np.int16)
        printed = (gray < 120) & (spread < 38)
        gray = gray.copy()
        gray[grown & ~printed] = 255
        steps.append("coloured ink removed")

    if cfg.remove_shadows:
        bg = cv2.medianBlur(cv2.dilate(gray, np.ones((15, 15), np.uint8)), 51)
        gray = cv2.divide(gray, bg, scale=255)
        steps.append("background flattened")
    if cfg.denoise:
        gray = cv2.fastNlMeansDenoising(gray, None, 12, 7, 21)
        steps.append("denoised")
    if cfg.sharpen:
        blur = cv2.GaussianBlur(gray, (0, 0), 2)
        gray = cv2.addWeighted(gray, 1.6, blur, -0.6, 0)
        steps.append("sharpened")
    if cfg.binarise:
        gray = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 41, 15)
        steps.append("binarised")
    return Cleaned(gray, colour, ink, angle, steps)


def remove_long_lines(gray: np.ndarray, min_len: int = 70, max_thick: int = 9) -> np.ndarray:
    """Erase long thin near-horizontal strokes (pen strike-throughs, ruled lines) while
    keeping the letters they cross. Printed characters never contain a horizontal run this
    long, so only lines are touched. Used as an alternative reading, not as the default."""
    ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    runs = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, min_len), np.uint8))
    tall = cv2.morphologyEx(runs, cv2.MORPH_OPEN, np.ones((max_thick + 1, 1), np.uint8))
    lines = cv2.subtract(runs, cv2.dilate(tall, np.ones((3, 1), np.uint8)))      # drop solid blocks
    lines = cv2.dilate(lines, np.ones((3, 1), np.uint8))
    # Where a letter stroke passes through the line there is ink just above and just below it.
    k = max_thick // 2 + 2
    above = np.zeros_like(ink); above[k:] = ink[:-k]
    below = np.zeros_like(ink); below[:-k] = ink[k:]
    not_line = cv2.bitwise_and(ink, cv2.bitwise_not(lines))
    up = np.zeros_like(ink); up[k:] = not_line[:-k]
    down = np.zeros_like(ink); down[:-k] = not_line[k:]
    crossing = cv2.bitwise_and(lines, cv2.bitwise_and(up, down))
    erase = cv2.bitwise_and(lines, cv2.bitwise_not(crossing))
    out = gray.copy()
    out[erase > 0] = 255
    return out
