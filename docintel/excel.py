"""Excel export: clean data sheet + everything a reviewer needs to trust or fix it."""
from __future__ import annotations

import io
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from PIL import Image

from .models import Record, Report
from .pipeline import Result, row_crops
from .profiles import ippd
from .validate import status

HEAD_FILL = PatternFill("solid", start_color="1F3864")
HEAD_FONT = Font(bold=True, color="FFFFFF", name="Arial", size=10)
BODY_FONT = Font(name="Arial", size=10)
FILLS = {"error": PatternFill("solid", start_color="F8CBAD"), "review": PatternFill("solid", start_color="FFE699"),
         "info": PatternFill("solid", start_color="DDEBF7")}
OK_FILL = PatternFill("solid", start_color="C6E0B4")
THIN = Border(bottom=Side(style="thin", color="D9D9D9"))
MONEY_FMT = "#,##0.00"
RANK = {"error": 0, "review": 1, "info": 2}


def _header(ws, titles: list[str], widths: list[float]) -> None:
    ws.append(titles)
    for i, w in enumerate(widths, 1):
        c = ws.cell(row=1, column=i)
        c.fill, c.font = HEAD_FILL, HEAD_FONT
        c.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    ws.row_dimensions[1].height = 30


def _money(v: str):
    d = ippd.parse_money(v)
    return float(d) if d is not None else (v or None)


def _notes(rec: Record, severities: tuple[str, ...]) -> str:
    return "; ".join(f"{ippd.LABELS.get(f.field, f.field)}: {f.reason}" for f in rec.flags if f.severity in severities)


def _alts(alts: dict[str, str]) -> str:
    return " | ".join(f"{e}: '{v}'" for e, v in alts.items())


def _strip_png(strip, width_px: int = 900) -> tuple[XLImage, int]:
    im = Image.fromarray(strip)
    h = max(int(im.height * width_px / im.width), 1)
    im = im.resize((width_px, h), Image.LANCZOS).convert("L")
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    buf.seek(0)
    x = XLImage(buf)
    return x, h


def write_workbook(res: Result, out: Path, with_images: bool = True) -> dict:
    wb = Workbook()

    # ------------------------------------------------------------- Records
    ws = wb.active
    ws.title = "Records"
    cols = ["Source file", "Page", "Deduction", "Month", "Year", "Vote", "Employer"] + \
           [ippd.LABELS[c] for c in ippd.COLUMNS] + ["Pen marks / handwriting", "Status", "Needs checking"]
    _header(ws, cols, [24, 6, 30, 11, 6, 6, 34, 6, 13, 7, 32, 12, 14, 14, 14, 11, 10, 70])
    first_data_col = 8
    counts = {"OK": 0, "REVIEW": 0, "ERROR": 0}
    for rep in res.reports:
        for i, rec in enumerate(rep.records, 1):
            st = status(rec)
            counts[st] += 1
            v = rec.values
            ws.append([rep.source, rec.page, rep.meta.get("deduction"), rep.meta.get("month"), rep.meta.get("year"),
                       rep.meta.get("vote"), rep.meta.get("employer"),
                       int(v["seq"]) if v.get("seq", "").isdigit() else (v.get("seq") or None),
                       v.get("personal_no") or None, v.get("title") or None, v.get("name") or None, v.get("id_no") or None,
                       _money(v.get("amount", "")), _money(v.get("balance", "")), v.get("remarks") or None,
                       v.get("hand_note") or None, st, _notes(rec, ("error", "review")) or None])
            row = ws.max_row
            for c in range(1, len(cols) + 1):
                ws.cell(row=row, column=c).font = BODY_FONT
            for k, col in enumerate(ippd.COLUMNS):
                cell = ws.cell(row=row, column=first_data_col + k)
                if col in ippd.TEXT_COLUMNS:
                    cell.number_format = "@"          # identifiers stay text: leading zeros survive
                    cell.alignment = Alignment(horizontal="left")
                elif col in ippd.MONEY_COLUMNS:
                    cell.number_format = MONEY_FMT
                flags = sorted((f for f in rec.flags if f.field == col), key=lambda f: RANK[f.severity])
                if flags and col != "seq":
                    cell.fill = FILLS[flags[0].severity]
                    text = "\n".join(f"{f.reason}" + (f"\n  {_alts(f.alternatives)}" if f.alternatives else "") for f in flags)
                    cell.comment = Comment(text[:1500], "DocIntel", width=420, height=120)
            sc = ws.cell(row=row, column=len(cols) - 1)
            sc.fill = OK_FILL if st == "OK" else FILLS["error" if st == "ERROR" else "review"]
            if any(f.field == "row" and f.severity != "info" for f in rec.flags):
                for c in range(first_data_col, len(cols) - 1):
                    if ws.cell(row=row, column=c).fill.fill_type is None:
                        ws.cell(row=row, column=c).fill = FILLS["review"]
    ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{max(ws.max_row, 1)}"

    # ------------------------------------------------------------- Reports
    wr = wb.create_sheet("Reports")
    _header(wr, ["Source file", "Pages", "Deduction", "Month", "Year", "Vote", "Employer", "Rows printed", "Rows extracted",
                 "Amount total printed", "Amount extracted", "Balance total printed", "Balance extracted",
                 "Totals check", "Rows needing review", "Notes"], [24, 9, 30, 11, 6, 6, 34, 9, 9, 15, 15, 15, 15, 12, 10, 80])
    balanced = 0
    for rep in res.reports:
        c = rep.checks
        oks = [c.get("rows_ok"), c.get("amount_ok"), c.get("balance_ok")]
        verdict = "PAGES MISSING" if c.get("missing_pages") else "MISMATCH" if False in oks else "NOT CHECKED" if None in oks else "BALANCED"
        balanced += verdict == "BALANCED"
        pages = f"{rep.pages[0]}-{rep.pages[-1]}" if len(rep.pages) > 1 else str(rep.pages[0]) if rep.pages else ""
        need = sum(1 for r in rep.records if status(r) != "OK")
        wr.append([rep.source, pages, rep.meta.get("deduction"), rep.meta.get("month"), rep.meta.get("year"), rep.meta.get("vote"),
                   rep.meta.get("employer"), c.get("rows_printed"), c.get("rows_extracted"),
                   float(c["amount_printed"]) if c.get("amount_printed") else None, float(c.get("amount_extracted") or 0),
                   float(c["balance_printed"]) if c.get("balance_printed") else None, float(c.get("balance_extracted") or 0),
                   verdict, need, "; ".join(f.reason for f in rep.flags if f.severity != "info") or None])
        row = wr.max_row
        for col in range(1, 17):
            wr.cell(row=row, column=col).font = BODY_FONT
        for col in (10, 11, 12, 13):
            wr.cell(row=row, column=col).number_format = MONEY_FMT
        wr.cell(row=row, column=14).fill = OK_FILL if verdict == "BALANCED" else FILLS["error" if verdict in ("MISMATCH", "PAGES MISSING") else "review"]
        wr.cell(row=row, column=16).alignment = Alignment(wrap_text=True, vertical="top")

    # ------------------------------------------------------------- Review
    wv = wb.create_sheet("Review")
    _header(wv, ["Source file", "Page", "Row", "Personal No.", "Field", "Value used", "What each engine read", "Why",
                 "Severity", "Scan of the row"], [22, 6, 6, 13, 14, 26, 55, 55, 9, 130])
    todo: list[tuple[Report, int, Record]] = [(rep, i, r) for rep in res.reports for i, r in enumerate(rep.records, 1) if status(r) != "OK"]
    crops = {}
    if with_images and todo:
        wanted: dict[tuple[str, int], list[Record]] = {}
        for rep, _, r in todo:
            wanted.setdefault((rep.source, r.page), []).append(r)
        crops = row_crops(res, wanted)
    for rep, i, rec in todo:
        flags = sorted((f for f in rec.flags if f.severity in ("error", "review")), key=lambda f: RANK[f.severity])
        start = wv.max_row + 1
        for f in flags:
            wv.append([rep.source, rec.page, i, rec.values.get("personal_no"), ippd.LABELS.get(f.field, f.field),
                       rec.values.get(f.field, "") if f.field in rec.values else None, _alts(f.alternatives) or None, f.reason, f.severity.upper()])
            row = wv.max_row
            for c in range(1, 10):
                cell = wv.cell(row=row, column=c)
                cell.font, cell.alignment = BODY_FONT, Alignment(wrap_text=True, vertical="top")
            wv.cell(row=row, column=4).number_format = "@"
            wv.cell(row=row, column=6).number_format = "@"
            wv.cell(row=row, column=9).fill = FILLS[f.severity]
        strip = crops.get(id(rec))
        if strip is not None:
            img, h = _strip_png(strip)
            wv.add_image(img, f"J{start}")
            need = h * 0.75 + 4
            per = max(need / max(len(flags), 1), 30)
            for r_ in range(start, start + len(flags)):
                wv.row_dimensions[r_].height = per

    # ------------------------------------------------------------- Audit
    wa = wb.create_sheet("Audit")
    _header(wa, ["Source file", "Page", "Row", "Personal No.", "Field", "Value used", "What each engine read", "What happened"],
            [22, 6, 6, 13, 14, 26, 60, 90])
    for rep in res.reports:
        for i, rec in enumerate(rep.records, 1):
            for f in rec.flags:
                if f.severity == "info" and f.field != "seq":
                    wa.append([rep.source, rec.page, i, rec.values.get("personal_no"), ippd.LABELS.get(f.field, f.field),
                               rec.values.get(f.field, "") if f.field in rec.values else None, _alts(f.alternatives) or None, f.reason])
            for c in rec.corrections:
                wa.append([rep.source, rec.page, i, rec.values.get("personal_no"), ippd.LABELS.get(c["field"], c["field"]), c["to"],
                           _alts({e: v.get(c["field"], "") for e, v in rec.raw.items()}),
                           f"AUTOMATIC CHOICE: '{c['from']}' -> '{c['to']}': {c['reason']}"])
    for row in wa.iter_rows(min_row=2):
        for cell in row:
            cell.font = BODY_FONT
        row[3].number_format = row[5].number_format = "@"

    # ------------------------------------------------------------- Other pages
    wo = wb.create_sheet("Other pages")
    _header(wo, ["Source file", "Page", "Kind", "Content (as read, unverified)"], [24, 6, 22, 30])
    for t in res.loose:
        wo.append([t.source, t.page, "unknown page type", t.note])
        for r in t.rows:
            wo.append([t.source, t.page, "row"] + r)
    for rep in res.reports:
        for u in rep.unparsed:
            wo.append([rep.source, u["page"], "text outside the table" if u.get("after_totals") else "line not understood", u["text"]])
    for row in wo.iter_rows(min_row=2):
        for cell in row:
            cell.font = BODY_FONT

    # ------------------------------------------------------------- About
    wi = wb.create_sheet("About")
    wi.column_dimensions["A"].width = 30
    wi.column_dimensions["B"].width = 110
    total = sum(counts.values())
    lines = [("DocIntel processing report", ""), ("Run started", res.run.get("started")), ("Version", res.run.get("docintel")),
             ("Engines used", ", ".join(res.run.get("engines", []))),
             ("Engines not available", "; ".join(f"{k}: {v}" for k, v in res.run.get("engines_skipped", {}).items()) or "none"),
             ("Processing time (s)", res.run.get("seconds_total")), ("", ""),
             ("Reports found", len(res.reports)), ("Reports balanced with printed totals", balanced),
             ("Rows extracted", total), ("Rows OK", counts["OK"]), ("Rows to review", counts["REVIEW"]), ("Rows with errors", counts["ERROR"]),
             ("Pages of unknown type", len(res.loose)), ("", ""),
             ("How to read this workbook", ""),
             ("Records", "The extracted data. Yellow = uncertain, red = breaks a rule, blue = engines disagreed but the value was settled (see Audit). Hover a coloured cell for details."),
             ("Reports", "One line per report with the totals printed on the document against the totals of the extracted rows."),
             ("Review", "Every value that needs a human decision, with the scan of that row."),
             ("Audit", "Every disagreement between engines and every automatic choice, with all readings kept."),
             ("Other pages", "Pages that are not a known report type, and text found outside the tables (e.g. handwritten notes)."),
             ("Rules", "No value is invented. Every value shown was read from the page by at least one OCR engine. Personal and ID numbers are stored as text so leading zeros are kept.")]
    for a, b in lines:
        wi.append([a, b])
    wi["A1"].font = Font(bold=True, size=14, name="Arial")
    for row in wi.iter_rows(min_row=2):
        row[0].font = Font(bold=True, name="Arial", size=10)
        row[1].font = BODY_FONT
        row[1].alignment = Alignment(wrap_text=True, vertical="top", horizontal="left")

    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    return {"rows": total, **counts, "reports": len(res.reports), "reports_balanced": balanced, "other_pages": len(res.loose)}
