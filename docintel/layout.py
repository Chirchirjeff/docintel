"""Geometry helpers: words -> text lines, and a geometry-only table for unknown pages."""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median

from .models import Word


@dataclass
class Line:
    words: list[Word]

    @property
    def y0(self) -> float:
        return min(w.y0 for w in self.words)

    @property
    def y1(self) -> float:
        return max(w.y1 for w in self.words)

    @property
    def cy(self) -> float:
        return median(w.cy for w in self.words)

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)


def group_lines(words: list[Word]) -> list[Line]:
    """Cluster words into horizontal text lines by vertical position."""
    words = [w for w in words if w.text.strip()]
    if not words:
        return []
    heights = sorted(w.h for w in words)
    h = heights[len(heights) // 2] or 1.0
    # Unusually tall boxes (stamps, pen strokes, merged glyphs) must not drag lines together.
    lines: list[list[Word]] = []
    centres: list[float] = []
    for w in sorted(words, key=lambda w: w.cy):
        cy = w.cy if w.h < 1.8 * h else w.y1 - h / 2
        if lines and abs(cy - centres[-1]) < 0.55 * h:
            lines[-1].append(w)
            n = len(lines[-1])
            centres[-1] += (cy - centres[-1]) / n
        else:
            lines.append([w])
            centres.append(cy)
    return [Line(sorted(ws, key=lambda w: w.x0)) for ws in lines]


def loose_table(words: list[Word], page_width: int) -> list[list[str]]:
    """Rows and columns from whitespace alone. Used for pages that match no profile;
    the result is always marked for review."""
    lines = group_lines(words)
    if not lines:
        return []
    h = median(w.h for ln in lines for w in ln.words) or 1.0
    # A column gap is an x-range that almost no line has ink in.
    covered = [0] * (page_width + 1)
    for ln in lines:
        seen: set[int] = set()
        for w in ln.words:
            seen.update(range(max(int(w.x0), 0), min(int(w.x1), page_width) + 1))
        for x in seen:
            covered[x] += 1
    limit = max(1, int(0.08 * len(lines)))
    cuts: list[float] = []
    x = 0
    first = min(w.x0 for ln in lines for w in ln.words)
    last = max(w.x1 for ln in lines for w in ln.words)
    while x <= page_width:
        if covered[x] <= limit:
            s = x
            while x <= page_width and covered[x] <= limit:
                x += 1
            if x - s >= 1.5 * h and s > first and x < last:
                cuts.append((s + x) / 2)
        else:
            x += 1
    rows: list[list[str]] = []
    for ln in lines:
        cells = [""] * (len(cuts) + 1)
        for w in ln.words:
            i = sum(1 for c in cuts if w.cx > c)
            cells[i] = (cells[i] + " " + w.text).strip()
        rows.append(cells)
    return rows
