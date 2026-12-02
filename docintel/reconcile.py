"""Combine several independent readings of the same page into one set of records.

Principle: a value is only ever chosen from what an engine actually read. Agreement
between engines raises confidence; disagreement is surfaced, never hidden.
"""
from __future__ import annotations

from typing import Callable

from rapidfuzz import fuzz

from .models import Record
from .profiles.ippd import PageRead, RowRead

GAP = -0.3


def _key(r: RowRead) -> str:
    v = r.values
    return f"{v.get('personal_no', '')}|{v.get('name', '')}|{v.get('id_no', '')}|{v.get('amount', '')}"


def align(a: list[RowRead], b: list[RowRead]) -> list[tuple[int | None, int | None]]:
    """Global alignment of two row lists (rows keep their order; either side may miss rows)."""
    n, m = len(a), len(b)
    ka, kb = [_key(r) for r in a], [_key(r) for r in b]
    hs = sorted(r.y1 - r.y0 for r in a + b)
    h = (hs[len(hs) // 2] if hs else 30.0) or 30.0

    def similarity(i: int, j: int) -> float:
        """-1..1. Rows at the same height on the page are the same row even if one engine
        garbled it; rows far apart are never the same row."""
        dy = abs((a[i].y0 + a[i].y1) / 2 - (b[j].y0 + b[j].y1) / 2) / h
        if dy > 2.5:
            return -1.0
        text = fuzz.ratio(ka[i], kb[j]) / 50 - 1
        return max(text, 1 - 1.2 * dy)

    sim = [[similarity(i, j) for j in range(m)] for i in range(n)]
    score = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        score[i][0] = i * GAP
    for j in range(1, m + 1):
        score[0][j] = j * GAP
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            score[i][j] = max(score[i - 1][j - 1] + sim[i - 1][j - 1], score[i - 1][j] + GAP, score[i][j - 1] + GAP)
    out: list[tuple[int | None, int | None]] = []
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0 and abs(score[i][j] - (score[i - 1][j - 1] + sim[i - 1][j - 1])) < 1e-9:
            out.append((i - 1, j - 1)); i -= 1; j -= 1
        elif i > 0 and abs(score[i][j] - (score[i - 1][j] + GAP)) < 1e-9:
            out.append((i - 1, None)); i -= 1
        else:
            out.append((None, j - 1)); j -= 1
    return out[::-1]


def family(engine: str) -> str:
    """Engines that share a recogniser make the same mistakes, so together they count as
    one voice ('tesseract' and 'tesseract_nolines' are one family)."""
    return engine.split("_")[0] if engine.startswith("tesseract") else engine


def vote(readings: dict[str, str], valid: Callable[[str], bool] | None = None) -> tuple[str, str, float]:
    """Pick a value from {engine: text}. Returns (value, how, confidence) where how is
    'unanimous' | 'single' | 'majority' | 'valid-only' | 'tie'. Engine order = priority.
    Each engine family has one vote, split between its members if they disagree."""
    if not readings:
        return "", "single", 0.0
    fams: dict[str, list[str]] = {}
    for e, v in readings.items():
        fams.setdefault(family(e), []).append(v)
    weight: dict[str, float] = {}
    for vals in fams.values():
        for v in vals:
            weight[v] = weight.get(v, 0.0) + 1 / len(vals)
    total = float(len(fams))
    order = list(dict.fromkeys(readings.values()))
    top = max(order, key=lambda v: (weight[v], -order.index(v)))
    if len(weight) == 1:
        return (top, "single", 0.7) if total == 1 else (top, "unanimous", 0.99)
    ok = [v for v in order if valid is None or valid(v)]
    if weight[top] > total / 2 and (top in ok or not ok):
        return top, "majority", 0.85
    if len(ok) == 1:
        return ok[0], "valid-only", 0.6
    pool = ok or order
    best = max(pool, key=lambda v: (weight[v], -order.index(v)))
    return best, "tie", 0.4


def merge_page(reads: list[PageRead], columns: list[str], normalise: Callable[[str, str], str],
               validate: Callable[[str, str], str | None], quiet_columns: set[str]) -> list[Record]:
    """reads: one PageRead per engine, in priority order."""
    reads = [r for r in reads if r.matched]
    if not reads:
        return []
    slots: list[dict[str, RowRead]] = [{reads[0].engine: r} for r in reads[0].rows]
    for pr in reads[1:]:
        reps = [next(iter(s.values())) for s in slots]
        new: list[dict[str, RowRead]] = []
        for i, j in align(reps, pr.rows):
            if i is not None and j is not None:
                slots[i][pr.engine] = pr.rows[j]; new.append(slots[i])
            elif i is not None:
                new.append(slots[i])
            else:
                new.append({pr.engine: pr.rows[j]})
        slots = new

    engines = [r.engine for r in reads]
    records: list[Record] = []
    for slot in slots:
        first = next(iter(slot.values()))
        rec = Record(page=reads[0].page, y0=first.y0, y1=first.y1, values={})
        rec.raw = {e: dict(r.values) for e, r in slot.items()}
        if len(engines) > 1 and len(slot) < len(engines):
            missing = ", ".join(e for e in engines if e not in slot)
            rec.flag("row", f"row read by {len(slot)} of {len(engines)} engines (not found by: {missing})",
                     "review" if len(slot) == 1 else "info")
        notes = {e: r.note for e, r in slot.items() if r.note}
        rec.values["hand_note"] = "Yes" if notes else ""
        if notes:
            rec.flag("hand_note", "handwriting beside this row (not reliably readable by OCR): " + " | ".join(f"{e}: '{v}'" for e, v in notes.items()), "info")
        marks = {e: r.extra for e, r in slot.items() if r.extra}
        if marks:
            rec.flag("row", "extra marks read on this row (pen ticks or notes?): " + " | ".join(f"{e}: '{v}'" for e, v in marks.items()), "info")
        for col in columns:
            readings = {e: normalise(col, r.values.get(col, "")) for e, r in slot.items()}
            value, how, conf = vote(readings, lambda v, c=col: validate(c, v) is None)
            rec.values[col] = value
            engine_conf = min((r.conf.get(col, 1.0) for r in slot.values() if normalise(col, r.values.get(col, "")) == value), default=1.0)
            rec.conf[col] = round(conf if how != "single" else max(0.3, engine_conf * 0.9), 3)
            if col in quiet_columns:
                continue
            if how == "majority":
                rec.flag(col, "engines disagreed; majority reading used", "info", **readings)
            elif how == "valid-only":
                rec.flag(col, "engines disagreed; used the only reading that fits the column rules", "review", **readings)
            elif how == "tie":
                rec.flag(col, "engines disagreed; no majority", "review", **readings)
            elif how == "single" and len(set(readings.values())) > 1:
                rec.flag(col, "readings differ and only one kind of engine saw this row", "review", **readings)
            elif how == "single" and len(engines) == 1 and engine_conf < 0.6:
                rec.flag(col, f"low OCR confidence ({engine_conf:.0%})", "review", **readings)
        records.append(rec)
    return records


def vote_dicts(dicts: dict[str, dict[str, str]], keys: list[str], normalise: Callable[[str, str], str] | None = None) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    """Vote key by key over {engine: {key: text}}. Empty readings do not vote.
    Returns (chosen, disagreements)."""
    chosen: dict[str, str] = {}
    disagreements: dict[str, dict[str, str]] = {}
    for k in keys:
        readings = {e: (normalise(k, d.get(k, "")) if normalise else d.get(k, "").strip()) for e, d in dicts.items()}
        readings = {e: v for e, v in readings.items() if v}
        if not readings:
            continue
        value, how, _ = vote(readings)
        chosen[k] = value
        if how in ("majority", "tie"):
            disagreements[k] = readings
    return chosen, disagreements
