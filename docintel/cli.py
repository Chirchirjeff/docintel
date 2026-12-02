"""Command line entry point:  python -m docintel process <files...> -o outputs/"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import ingest
from .excel import write_workbook
from .pipeline import DEFAULT_ENGINES, run


def _pages(spec: str | None) -> set[int] | None:
    if not spec:
        return None
    out: set[int] = set()
    for part in spec.split(","):
        a, _, b = part.partition("-")
        out.update(range(int(a), int(b or a) + 1))
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="docintel", description="Scanned documents -> verified Excel")
    sub = p.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("process", help="process PDFs / images (or folders of them)")
    pr.add_argument("inputs", nargs="+", type=Path)
    pr.add_argument("-o", "--out", type=Path, default=Path("outputs"))
    pr.add_argument("--name", default=None, help="output file name without extension")
    pr.add_argument("--engines", default=",".join(DEFAULT_ENGINES), help="comma separated: paddleocr,tesseract,cloud")
    pr.add_argument("--no-text-layer", action="store_true", help="ignore text already embedded in the PDF")
    pr.add_argument("--preprocess", default="light", choices=["none", "light", "strong"])
    pr.add_argument("--pages", default=None, help="e.g. 1-3,7")
    pr.add_argument("--no-images", action="store_true", help="do not embed row scans in the Review sheet")
    a = p.parse_args(argv)

    files: list[Path] = []
    for inp in a.inputs:
        if inp.is_dir():
            files += sorted(f for f in inp.iterdir() if f.suffix.lower() in ingest.SUPPORTED)
        elif inp.suffix.lower() in ingest.SUPPORTED and inp.exists():
            files.append(inp)
        else:
            print(f"skipping {inp}: not a supported file", file=sys.stderr)
    if not files:
        print("nothing to process", file=sys.stderr)
        return 2

    res = run(files, a.out / "work", [e for e in a.engines.split(",") if e], not a.no_text_layer, a.preprocess,
              _pages(a.pages), progress=lambda s: print(s, flush=True))
    name = a.name or (files[0].stem if len(files) == 1 else "batch")
    xlsx = a.out / f"{name}.xlsx"
    summary = write_workbook(res, xlsx, with_images=not a.no_images)
    (a.out / f"{name}.json").write_text(json.dumps(res.to_json(), indent=1, default=str))
    print(json.dumps({**summary, "engines": res.run["engines"], "skipped": res.run["engines_skipped"],
                      "seconds": res.run["seconds_total"], "excel": str(xlsx)}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
