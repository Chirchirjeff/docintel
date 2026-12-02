"""Compare another tool's Excel export (e.g. Adobe Acrobat's) with DocIntel's result,
using only rows DocIntel could verify (report balanced with its printed total, row OK).

    python tools/compare_with_export.py outputs/x.json "samples/.../export.xlsx" "source.pdf"
"""
import json
import re
import sys

import openpyxl


def main(result_json: str, export_xlsx: str, source: str) -> None:
    res = json.load(open(result_json))
    rows = []
    for ws in openpyxl.load_workbook(export_xlsx, data_only=True):
        for r in ws.iter_rows(values_only=True):
            cells = [c for c in r if c is not None and str(c).strip()]
            if cells:
                rows.append(cells)
    by_pn: dict[str, list[list]] = {}
    for cells in rows:
        for pn in set(re.findall(r"(?<!\d)\d{10}(?!\d)", " ".join(str(c) for c in cells))):
            by_pn.setdefault(pn, []).append(cells)

    n = found = own_cell = id_exact = id_zero_lost = amount_num = clean = 0
    for rep in res["reports"]:
        c = rep["checks"]
        if rep["source"] != source or not (c.get("rows_ok") and c.get("amount_ok") and c.get("balance_ok")):
            continue
        for rec in rep["records"]:
            if any(f["severity"] in ("error", "review") for f in rec["flags"]):
                continue
            v = rec["values"]
            n += 1
            amount = float(v["amount"].replace(",", ""))
            cands = by_pn.get(v["personal_no"], [])
            if not cands:
                continue
            found += 1
            best = max(cands, key=lambda cells: sum([
                any(str(x) == v["id_no"] for x in cells), any(isinstance(x, (int, float)) and float(x) == amount for x in cells)]))
            a = any(str(x).strip() == v["personal_no"] for x in best)
            b = any(isinstance(x, str) and x.strip() == v["id_no"] for x in best)
            z = v["id_no"].startswith("0") and any(isinstance(x, (int, float)) and str(int(x)) == v["id_no"].lstrip("0") for x in best)
            m = any(isinstance(x, (int, float)) and not isinstance(x, bool) and float(x) == amount for x in best)
            own_cell += a; id_exact += b or (not v["id_no"].startswith("0") and any(str(x) == v["id_no"] for x in best))
            id_zero_lost += z; amount_num += m
            clean += a and m and (b or (not v["id_no"].startswith("0") and any(str(x) == v["id_no"] for x in best)))
    pct = lambda x: f"{x} ({100 * x / n:.1f}%)" if n else "n/a"
    print(json.dumps({"verified_rows_compared": n, "row_present_in_export": pct(found),
                      "personal_no_in_its_own_cell": pct(own_cell), "id_number_intact": pct(id_exact),
                      "id_number_lost_leading_zeros": pct(id_zero_lost), "amount_is_a_correct_number": pct(amount_num),
                      "row_fully_usable": pct(clean)}, indent=1))


if __name__ == "__main__":
    main(*sys.argv[1:4])
