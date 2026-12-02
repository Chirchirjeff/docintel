"""The processing pipeline: ingest -> clean -> OCR (several engines) -> structure ->
reconcile -> validate. Produces a Result that excel.py / JSON export consume."""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

import cv2
from rapidfuzz import fuzz
import numpy as np

from . import __version__, ingest, reconcile, validate
from .engines import OCREngine, load
from .layout import loose_table
from .models import Flag, LooseTable, PageOCR, Record, Report, Word
from .preprocess import PreprocessConfig, clean, ink_thumbnail, rotate, row_ink
from .profiles import ippd

DEFAULT_ENGINES = ["paddleocr", "tesseract", "tesseract_nolines"]
QUIET_COLUMNS = {"seq"}     # the printed row counter: checked by position, not by vote


@dataclass
class Result:
    reports: list[Report] = field(default_factory=list)
    loose: list[LooseTable] = field(default_factory=list)
    run: dict = field(default_factory=dict)
    page_angles: dict[str, dict[int, float]] = field(default_factory=dict)   # source -> page -> deskew angle
    sources: dict[str, str] = field(default_factory=dict)                    # source name -> path

    def to_json(self) -> dict:
        return {"run": self.run, "reports": [asdict(r) for r in self.reports], "other_pages": [asdict(t) for t in self.loose]}


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _rotate_words(ocr: PageOCR, angle: float) -> PageOCR:
    """Move text-layer boxes into the deskewed image's coordinates."""
    if abs(angle) < 0.03:
        return ocr
    m = cv2.getRotationMatrix2D((ocr.width / 2, ocr.height / 2), angle, 1.0)
    words = []
    for w in ocr.words:
        cx, cy = m @ np.array([w.cx, w.cy, 1.0])
        hw, hh = (w.x1 - w.x0) / 2, (w.y1 - w.y0) / 2
        words.append(Word(w.text, cx - hw, cy - hh, cx + hw, cy + hh, w.conf))
    return PageOCR(ocr.engine, ocr.page, ocr.width, ocr.height, words)


def _load_raw(path: Path | str) -> PageOCR:
    d = json.loads(Path(path).read_text())
    return PageOCR(d["engine"], d["page"], d["width"], d["height"], [Word(**w) for w in d["words"]])


def _clean_and_store(rgb: np.ndarray, cfg: PreprocessConfig, angle_file: Path):
    cleaned = clean(rgb, cfg)
    angle_file.write_text(f"{cleaned.angle:.4f}")
    if cleaned.ink_mask.any():
        cv2.imwrite(str(angle_file.with_suffix(".ink.png")), ink_thumbnail(cleaned.ink_mask))
    return cleaned


def _new_report(source: str, meta: dict[str, str]) -> Report:
    return Report(source=source, meta={k: v for k, v in meta.items() if k not in ("report_page",)})


def process_file(path: Path, work_dir: Path, engines: list[OCREngine], use_text_layer: bool = True,
                 preset: str = "light", pages: set[int] | None = None,
                 progress: Callable[[str], None] | None = None) -> tuple[list[Report], list[LooseTable], dict[int, float], dict]:
    """Process one document. Raw OCR for every page and engine is written to
    work_dir/raw/<sha>/ and reused on the next run, so re-runs never repeat OCR."""
    say = progress or (lambda s: None)
    cfg = PreprocessConfig.preset(preset)
    raw_dir = work_dir / "raw" / f"{path.stem}-{_sha(path)[:12]}-{preset}"
    raw_dir.mkdir(parents=True, exist_ok=True)

    reports: list[Report] = []
    loose: list[LooseTable] = []
    angles: dict[int, float] = {}
    stats = {"pages": 0, "seconds": {}, "preprocessing": preset}
    current: Report | None = None
    closed = True
    n_pages = ingest.page_count(path)

    for page_no, rgb, layer in ingest.iter_pages(path):
        if pages and page_no not in pages:
            continue
        stats["pages"] += 1
        say(f"{path.name}: page {page_no}/{n_pages}")
        cleaned = None
        angle_file = raw_dir / f"page_{page_no:04d}.angle"
        ocrs: list[PageOCR] = []
        for eng in engines:
            f = raw_dir / f"page_{page_no:04d}.{eng.name}.json"
            if f.exists() and angle_file.exists():
                ocrs.append(_load_raw(f))
                continue
            if cleaned is None:
                cleaned = _clean_and_store(rgb, cfg, angle_file)
            t = time.time()
            ocr = eng.read(cleaned.image, page_no)
            stats["seconds"][eng.name] = stats["seconds"].get(eng.name, 0.0) + time.time() - t
            f.write_text(json.dumps(ocr.to_dict()))
            ocrs.append(ocr)
        if not angle_file.exists():
            cleaned = _clean_and_store(rgb, cfg, angle_file)
        angle = float(angle_file.read_text())
        angles[page_no] = angle
        if use_text_layer and layer is not None:
            (raw_dir / f"page_{page_no:04d}.{layer.engine}.json").write_text(json.dumps(layer.to_dict()))
            ocrs.append(_rotate_words(layer, angle))
        if not ocrs:
            continue

        reads = [ippd.parse_page(o) for o in ocrs]
        anchors = next((r.anchors for r in reads if r.matched and r.anchors), None)
        if anchors is not None:
            reads = [r if r.matched else ippd.parse_page(o, fallback=anchors) for r, o in zip(reads, ocrs)]
        matched = [r for r in reads if r.matched and (r.rows or r.totals)]

        if not matched:
            real = [o for o in ocrs if o.engine != "pdf_text_layer" and o.words]
            best = real[0] if real else max(ocrs, key=lambda o: len(o.words))
            rows = loose_table(best.words, best.width)
            if rows:
                loose.append(LooseTable(path.name, page_no, rows,
                                        f"Page does not match a known document type; rows and columns are by position only, as read by {best.engine}. Check every value."))
            continue

        records = reconcile.merge_page(matched, ippd.COLUMNS, ippd.normalise, ippd.validate_field, QUIET_COLUMNS)
        ink_file = angle_file.with_suffix(".ink.png")
        if ink_file.exists():
            thumb = cv2.imread(str(ink_file), cv2.IMREAD_GRAYSCALE)
            for rec in records:
                kind, share = row_ink(thumb, rec.y0, rec.y1)
                if kind == "struck":
                    rec.flag("row", "a pen line runs across this row: it may have been crossed out by hand", "review")
                elif kind == "covered":
                    rec.flag("row", "stamp or heavy pen ink covers part of this row: reading may be unreliable", "review")
                elif kind == "marks":
                    rec.flag("row", "pen marks or a handwritten note on this row", "info")
                if kind:
                    rec.values["hand_note"] = "Yes"
        meta, meta_dis = reconcile.vote_dicts({r.engine: r.meta for r in matched},
                                              ["deduction", "month", "year", "vote", "employer", "printed", "reference", "report_page"])
        totals, tot_dis = reconcile.vote_dicts({r.engine: r.totals for r in matched}, ["count", "amount", "balance"],
                                               lambda k, v: ippd.money_text(v) if k != "count" else v.strip())

        rp = meta.get("report_page", "")
        same = current is not None and fuzz.ratio(meta.get("deduction", ""), current.meta.get("deduction", "")) >= 80 and \
            (meta.get("month"), meta.get("year")) == (current.meta.get("month"), current.meta.get("year"))
        if closed or current is None or rp == "1":
            new = True
        elif rp.isdigit():
            new = False                      # page 2+ of a report whose totals we have not seen yet
        else:
            new = bool(meta.get("deduction")) and not same
        if new:
            if current is not None and not closed:
                current.flags.append(Flag("report", "report ended without a totals line", "review"))
            current = _new_report(path.name, meta)
            reports.append(current)
            closed = False
        current.pages.append(page_no)
        for k, v in meta.items():
            if k != "report_page":
                current.meta.setdefault(k, v)
        for k, readings in meta_dis.items():
            if k in ("deduction", "month", "year", "vote", "employer"):
                settled = k in ("deduction", "employer") or (k == "month" and meta.get(k) in ippd.MONTHS)
                current.flags.append(Flag("report", f"page {page_no}: engines read the heading '{k}' differently",
                                          "info" if settled else "review", readings))
        current.records.extend(records)
        for r in matched:
            for u in r.unparsed:
                current.unparsed.append({"page": page_no, "engine": r.engine, **u})
        if totals:
            current.totals = totals
            current.totals["as_read"] = next((r.totals.get("as_read", "") for r in matched if r.totals), "")
            for k, readings in tot_dis.items():
                current.flags.append(Flag("report", f"engines read the printed total '{k}' differently", "review", readings))
            closed = True

    if current is not None and not closed:
        current.flags.append(Flag("report", "report ended without a totals line", "review"))
    for rep in reports:
        _dedupe_unparsed(rep)
    return reports, loose, angles, stats


def _dedupe_unparsed(rep: Report) -> None:
    """Keep one copy of each leftover line (engines repeat each other)."""
    seen: dict[tuple[int, int], dict] = {}
    for u in rep.unparsed:
        key = (u["page"], round(u["y"] / 25))
        if key not in seen or len(u["text"]) > len(seen[key]["text"]):
            seen[key] = u
    rep.unparsed = sorted(seen.values(), key=lambda u: (u["page"], u["y"]))


def run(paths: list[Path], work_dir: Path, engine_names: list[str] | None = None, use_text_layer: bool = True,
        preset: str = "light", pages: set[int] | None = None, progress: Callable[[str], None] | None = None) -> Result:
    engines, skipped = load(engine_names or DEFAULT_ENGINES)
    if not engines and not use_text_layer:
        raise RuntimeError(f"no OCR engine available: {skipped}")
    res = Result()
    res.run = {"docintel": __version__, "started": time.strftime("%Y-%m-%d %H:%M:%S"),
               "engines": [e.name for e in engines] + (["pdf_text_layer (when the PDF has one)"] if use_text_layer else []),
               "engines_skipped": skipped, "files": {}}
    t0 = time.time()
    for path in paths:
        reports, loose, angles, stats = process_file(path, work_dir, engines, use_text_layer, preset, pages, progress)
        res.reports += reports
        res.loose += loose
        res.page_angles[path.name] = angles
        res.sources[path.name] = str(path)
        res.run["files"][path.name] = {**stats, "sha256": _sha(path)}
    _canonical_headings(res.reports)
    for rep in res.reports:
        validate.report_checks(rep)
    validate.cross_checks(res.reports)
    res.run["seconds_total"] = round(time.time() - t0, 1)
    for e in engines:
        e.close()
    return res


def _canonical_headings(reports: list[Report]) -> None:
    """The same heading is printed on every report of a kind. Where OCR spelled it slightly
    differently ("House-Rent" / "House Rent."), use the commonest spelling in the batch so
    that reports group cleanly. The text as read is kept in meta['<key>_as_read']."""
    for key in ("deduction", "employer"):
        squash = lambda t: re.sub(r"[^a-z0-9]", "", t.lower())
        groups: list[list[Report]] = []
        for rep in reports:
            v = rep.meta.get(key, "")
            if not v:
                continue
            for g in groups:
                if fuzz.ratio(squash(v), squash(g[0].meta[key])) >= 88:
                    g.append(rep)
                    break
            else:
                groups.append([rep])
        for g in groups:
            spellings: dict[str, int] = {}
            for rep in g:
                spellings[rep.meta[key]] = spellings.get(rep.meta[key], 0) + 1
            best = max(spellings, key=lambda t: (spellings[t], -len(re.findall(r"[^A-Za-z0-9 /()&]", t)), -len(t)))
            for rep in g:
                if rep.meta[key] != best:
                    rep.meta[f"{key}_as_read"] = rep.meta[key]
                    rep.meta[key] = best


def row_crops(res: Result, wanted: dict[tuple[str, int], list[Record]]) -> dict[int, np.ndarray]:
    """Cut the image strip of each wanted record from the (deskewed) original page, so a
    reviewer sees the evidence next to the value. Returns {id(record): RGB strip}."""
    out: dict[int, np.ndarray] = {}
    by_source: dict[str, dict[int, list[Record]]] = {}
    for (src, page), recs in wanted.items():
        by_source.setdefault(src, {})[page] = recs
    for src, pages in by_source.items():
        for page_no, rgb, _ in ingest.iter_pages(Path(res.sources[src])):
            if page_no not in pages:
                continue
            img = rotate(rgb, res.page_angles.get(src, {}).get(page_no, 0.0))
            h, w = img.shape[:2]
            for rec in pages[page_no]:
                pad = 0.45 * max(rec.y1 - rec.y0, 20)
                y0, y1 = int(max(rec.y0 - pad, 0)), int(min(rec.y1 + pad, h))
                if y1 > y0:
                    out[id(rec)] = img[y0:y1, int(0.04 * w):int(0.97 * w)].copy()
    return out
