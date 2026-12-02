"""Tests that need no OCR engine: structure, voting, validation and Excel typing."""
from decimal import Decimal
from pathlib import Path

import openpyxl

from docintel import reconcile, validate
from docintel.excel import write_workbook
from docintel.models import PageOCR, Report, Word
from docintel.pipeline import Result
from docintel.profiles import ippd

X = {"seq": 180, "pn": 285, "title": 498, "name": 575, "id": 1225, "amount_r": 1633, "balance_r": 1956, "remarks": 1990}


def _w(text, x0, y, right=False):
    w = 14 * len(text)
    return Word(text, x0 - w if right else x0, y, x0 if right else x0 + w, y + 26, 0.95)


def page(rows, total=None, engine="a", month="November-2005"):
    ws = [_w("IPPD", 650, 164), _w("-", 742, 164), _w("Payroll", 763, 164), _w("by-product:", 884, 164), _w("GOK", 1076, 164),
          _w("House", 1164, 164), _w("Rent", 1273, 164), _w("for", 1355, 164), _w("the", 1409, 164), _w("month", 1471, 164),
          _w("of", 1584, 164), _w(month, 1625, 164),
          _w("Employer", 255, 218), _w("(vote):", 435, 218), _w("22", 588, 218), _w("Ministry", 677, 218), _w("of", 816, 218),
          _w("Cooperative", 857, 218), _w("Development", 1060, 218),
          _w("Personal", 259, 362), _w("No.", 419, 362), _w("Officer's", 545, 362), _w("Name", 675, 362), _w("ID/PP", 1189, 362),
          Word("No.", 1305, 362, 1352, 388, 0.9), Word("Amount(Ksh)", 1431, 362, 1627, 388, 0.9), Word("Balance", 1729, 362, 1853, 388, 0.9),
          Word("(Ksh)", 1864, 362, 1945, 388, 0.9), _w("Remarks", 1992, 362)]
    y = 414
    for i, (pn, title, name, idn, amt, bal, rem) in enumerate(rows, 1):
        ws += [_w(f"{i}.", X["seq"], y), _w(pn, X["pn"], y), _w(title, X["title"], y)]
        x = X["name"]
        for part in name.split():
            ws.append(_w(part, x, y)); x += 14 * len(part) + 12
        ws.append(_w(idn, 1352, y, right=True))
        ws.append(_w(amt, X["amount_r"], y, right=True))
        if bal:
            ws.append(_w(bal, X["balance_r"], y, right=True))
        if rem:
            ws.append(_w(rem, X["remarks"], y))
        y += 50
    if total:
        ws += [_w(str(total[0]), 300, y), _w("Vote", 360, y), _w("Totals:", 430, y), _w("22", 600, y),
               _w(total[1], X["amount_r"], y, right=True), _w(total[2], X["balance_r"], y, right=True)]
    ws += [_w("Printed", 300, 3300), _w("November", 420, 3300), _w("23,", 560, 3300), _w("2005", 620, 3300), _w("-", 700, 3300),
           _w("U22/1996001581/200511Page", 730, 3300), _w("1", 1150, 3300)]
    return PageOCR(engine, 1, 2480, 3507, ws)


ROWS = [("1977071412", "Mr", "Joel Karanja Mwaura", "0346151", "500.00", "1,500.00", "Arrears"),
        ("1981104950", "Miss", "Roselyne Anyangu Nambuya", "8784110", "2,000.00", "47,600.00", "Arrears"),
        ("1988095982", "Mr", "Charles Mogeni Nyonga", "0406888", "2,000.00", "", "")]


def test_money():
    assert ippd.parse_money("22 ,000.00") == Decimal("22000.00")
    assert ippd.parse_money("1,400:00") == Decimal("1400.00")
    assert ippd.parse_money("Arrears") is None
    assert ippd.parse_money("500") is None


def test_parse_page_structure_and_leading_zeros():
    pr = ippd.parse_page(page(ROWS, (3, "4,500.00", "49,100.00")))
    assert pr.matched and len(pr.rows) == 3
    assert pr.meta["deduction"] == "GOK House Rent" and pr.meta["month"] == "November" and pr.meta["year"] == "2005"
    assert pr.meta["vote"] == "22" and pr.meta["report_page"] == "1"
    r = pr.rows[0].values
    assert (r["seq"], r["personal_no"], r["title"], r["name"], r["id_no"]) == ("1", "1977071412", "Mr", "Joel Karanja Mwaura", "0346151")
    assert (r["amount"], r["balance"], r["remarks"]) == ("500.00", "1,500.00", "Arrears")
    assert pr.rows[2].values["balance"] == "" and pr.rows[2].values["remarks"] == ""
    assert pr.totals == {"count": "3", "amount": "4,500.00", "balance": "49,100.00", "as_read": pr.totals["as_read"]}


def test_split_month_is_matched_to_a_month_name_only():
    assert ippd._parse_month("Decem ber-2005") == ("December", "2005")
    assert ippd._parse_month("Xyzzy-2005") == ("Xyzzy", "2005")


def _report(pages):
    reads = [ippd.parse_page(p) for p in pages]
    recs = reconcile.merge_page(reads, ippd.COLUMNS, ippd.normalise, ippd.validate_field, {"seq"})
    totals, _ = reconcile.vote_dicts({r.engine: r.totals for r in reads}, ["count", "amount", "balance"])
    rep = Report("t.pdf", [1], dict(reads[0].meta), recs, totals)
    validate.report_checks(rep)
    return rep


def test_agreeing_engines_balance_and_are_ok():
    rep = _report([page(ROWS, (3, "4,500.00", "49,100.00"), "a"), page(ROWS, (3, "4,500.00", "49,100.00"), "b")])
    assert rep.checks["rows_ok"] and rep.checks["amount_ok"] and rep.checks["balance_ok"]
    assert all(validate.status(r) == "OK" for r in rep.records)


def test_disagreement_is_settled_by_printed_total_and_logged():
    bad = [ROWS[0], (ROWS[1][0], "Miss", ROWS[1][2], "8784110", "2,600.00", "47,600.00", "Arrears"), ROWS[2]]
    rep = _report([page(bad, (3, "4,500.00", "49,100.00"), "a"), page(ROWS, (3, "4,500.00", "49,100.00"), "b")])
    rec = rep.records[1]
    assert rec.values["amount"] == "2,000.00" and rep.checks["amount_ok"]
    assert rec.corrections and rec.raw["a"]["amount"] == "2,600.00"      # raw reading kept


def test_unresolvable_mismatch_is_reported_not_hidden():
    bad = [ROWS[0], (ROWS[1][0], "Miss", ROWS[1][2], "8784110", "2,600.00", "47,600.00", "Arrears"), ROWS[2]]
    rep = _report([page(bad, (3, "4,500.00", "49,100.00"), "a"), page(bad, (3, "4,500.00", "49,100.00"), "b")])
    assert rep.checks["amount_ok"] is False
    assert rep.records[1].values["amount"] == "2,600.00"                # never altered without evidence
    assert any("adds up to" in f.reason for f in rep.flags)


def test_missing_row_in_one_engine_is_kept_and_flagged():
    rep = _report([page(ROWS[:2], (3, "4,500.00", "49,100.00"), "a"), page(ROWS, (3, "4,500.00", "49,100.00"), "b")])
    assert len(rep.records) == 3
    assert any(f.field == "row" for f in rep.records[2].flags)


def test_invalid_values_are_flagged():
    bad = [("197707141", "Mr", "Joel Karanja Mwaura", "0346151", "500.00", "1,500.00", "Co-op")]
    rep = _report([page(bad, (1, "500.00", "1,500.00"))])
    rec = rep.records[0]
    assert "personal_no" in {f.field for f in rec.flags} and validate.status(rec) == "ERROR"
    # unknown words beside a row are reported as a handwritten note, not stored as data
    assert rec.values["remarks"] == "" and rec.values["hand_note"] == "Yes"


def test_excel_keeps_leading_zeros_and_number_types(tmp_path: Path):
    rep = _report([page(ROWS, (3, "4,500.00", "49,100.00"), "a"), page(ROWS, (3, "4,500.00", "49,100.00"), "b")])
    out = tmp_path / "t.xlsx"
    summary = write_workbook(Result(reports=[rep], run={"engines": ["a", "b"]}), out, with_images=False)
    assert summary["rows"] == 3 and summary["reports_balanced"] == 1
    ws = openpyxl.load_workbook(out)["Records"]
    head = [c.value for c in ws[1]]
    row = {h: c for h, c in zip(head, ws[2])}
    assert row["ID/PP No."].value == "0346151" and row["ID/PP No."].number_format == "@"
    assert row["Personal No."].value == "1977071412"
    assert row["Amount (Ksh)"].value == 500.0 and row["Balance (Ksh)"].value == 1500.0


def test_api_rejects_disguised_files(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCINTEL_DATA", str(tmp_path))
    import importlib

    import docintel.api as api
    importlib.reload(api)
    from fastapi.testclient import TestClient
    client = TestClient(api.app)
    assert client.get("/").status_code == 200
    r = client.post("/jobs", files={"files": ("evil.pdf", b"MZ not a pdf", "application/pdf")})
    assert r.status_code == 415
    r = client.post("/jobs", files={"files": ("x.exe", b"MZ", "application/octet-stream")})
    assert r.status_code == 415
    assert client.get("/jobs/../../etc/passwd").status_code == 404
