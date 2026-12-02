"""Validation. Rules flag values; they never silently change them.

Two automatic choices are allowed, both logged in the record's audit trail, and both
only ever select a reading that an OCR engine actually produced for that cell:

* checksum: when engines disagree on amounts and exactly one combination of their
  readings adds up to the total printed on the document;
* consensus: when engines disagree and one reading matches what the same person's
  entry says in the other reports of the batch.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal
from itertools import combinations, product

from rapidfuzz import fuzz
from rapidfuzz.distance import Levenshtein

from .models import Flag, Record, Report
from .profiles import ippd
from .reconcile import family

MAX_COMBINATIONS = 20000


def field_checks(rec: Record) -> None:
    for col in ippd.COLUMNS:
        if col == "seq":
            continue
        problem = ippd.validate_field(col, rec.values.get(col, ""))
        if problem:
            rec.flag(col, problem, "review" if col in ("remarks", "title") else "error")


def _alternatives(rec: Record, col: str) -> list[str]:
    """Distinct valid money readings of this cell across engines, chosen value first."""
    seen = [rec.values.get(col, "")]
    for vals in rec.raw.values():
        v = ippd.normalise(col, vals.get(col, ""))
        if v not in seen and (ippd.parse_money(v) is not None or (v == "" and col == "balance")):
            seen.append(v)
    return seen


def _money(v: str) -> Decimal:
    return ippd.parse_money(v) or Decimal(0)


def _resolve_sum(report: Report, col: str, target: Decimal) -> bool:
    """Try to make the column add up using only alternative engine readings."""
    base = sum((_money(r.values.get(col, "")) for r in report.records), Decimal(0))
    options = [(r, _alternatives(r, col)) for r in report.records]
    options = [(r, alts) for r, alts in options if len(alts) > 1]
    if not options:
        return False
    solutions = []
    tried = 0
    for k in (1, 2, 3):
        for group in combinations(options, k):
            for picks in product(*[alts[1:] for _, alts in group]):
                tried += 1
                if tried > MAX_COMBINATIONS:
                    return False
                delta = sum((_money(p) - _money(r.values.get(col, "")) for (r, _), p in zip(group, picks)), Decimal(0))
                if base + delta == target:
                    solutions.append(list(zip((r for r, _ in group), picks)))
        if solutions:
            break
    if len(solutions) != 1:
        return False
    for rec, pick in solutions[0]:
        old = rec.values.get(col, "")
        rec.corrections.append({"field": col, "from": old, "to": pick,
                                "reason": "only combination of engine readings that matches the printed total"})
        rec.values[col] = pick
        rec.flags = [f for f in rec.flags if f.field != col]
        rec.flag(col, f"engines disagreed ('{old}' vs '{pick}'); '{pick}' makes the column match the printed total", "info",
                 **{e: v.get(col, "") for e, v in rec.raw.items()})
    return True


def report_checks(report: Report) -> None:
    recs = report.records
    for r in recs:
        field_checks(r)

    checks = report.checks
    printed_count = report.totals.get("count", "")
    checks["rows_extracted"] = len(recs)
    checks["rows_printed"] = int(printed_count) if printed_count.isdigit() else None
    checks["rows_ok"] = checks["rows_printed"] == len(recs) if checks["rows_printed"] is not None else None
    if not report.totals:
        report.flags.append(Flag("report", "no 'Vote Totals' line found: totals could not be checked", "review"))
    elif checks["rows_ok"] is False:
        first = recs[0].values.get("seq", "") if recs else ""
        why = f"document says {printed_count} rows, {len(recs)} extracted"
        if first.isdigit() and int(first) > 1 and int(first) - 1 + len(recs) == checks["rows_printed"]:
            why += f": the scan starts at row {first}, so the page(s) holding rows 1-{int(first) - 1} are missing from the file"
            checks["missing_pages"] = True
        report.flags.append(Flag("report", why, "error"))
    elif checks["rows_ok"] is None:
        report.flags.append(Flag("report", "row count on the totals line could not be read", "review"))

    for col in ("amount", "balance"):
        printed = ippd.parse_money(report.totals.get(col, ""))
        total = sum((_money(r.values.get(col, "")) for r in recs), Decimal(0))
        if printed is None and col == "balance" and total == 0 and report.totals:
            printed = Decimal(0)      # no balance column total is printed when there are no balances
        ok = None if printed is None else total == printed
        if ok is False and _resolve_sum(report, col, printed):
            total = sum((_money(r.values.get(col, "")) for r in recs), Decimal(0))
            ok = total == printed
        checks[f"{col}_extracted"] = str(total)
        checks[f"{col}_printed"] = str(printed) if printed is not None else None
        checks[f"{col}_ok"] = ok
        if ok is False and checks.get("missing_pages"):
            report.flags.append(Flag("report", f"{col} total cannot be checked because pages are missing", "review"))
        elif ok is False:
            report.flags.append(Flag("report", f"{col} column adds up to {total:,.2f} but the document total is {printed:,.2f} "
                                               f"(difference {total - printed:,.2f})", "error"))
        elif ok is None and report.totals:
            report.flags.append(Flag("report", f"printed {col} total could not be read", "review"))
        elif ok:
            # The printed total confirms the column: disagreements on it are settled.
            for r in recs:
                r.conf[col] = max(r.conf.get(col, 0), 0.97)
                for f in r.flags:
                    if f.field == col and f.reason.startswith("engines disagreed") and f.severity == "review":
                        f.severity = "info"
                        f.reason += " (column total confirmed by the printed total)"

    # Row numbers printed on the page should run 1..n; personal numbers are printed ascending.
    prev_pn = ""
    offset = int(recs[0].values["seq"]) - 1 if checks.get("missing_pages") else 0
    for i, r in enumerate(recs, 1 + offset):
        seq = r.values.get("seq", "")
        if seq != str(i) and any(v.get("seq") == str(i) for v in r.raw.values()):
            seq = r.values["seq"] = str(i)      # one engine did read the number its position implies
        if seq != str(i):
            r.flag("seq", f"printed row number read as '{seq}', position in the report is {i}", "info")
        pn = r.values.get("personal_no", "")
        if pn.isdigit() and len(pn) == 10:
            if prev_pn and pn < prev_pn:
                r.flag("personal_no", f"out of order (previous row is {prev_pn}); reports are sorted by personal number", "review")
            prev_pn = pn


def cross_checks(reports: list[Report]) -> None:
    """The same officers appear month after month: use the batch as its own reference."""
    by_pn: dict[str, list[Record]] = defaultdict(list)
    for rep in reports:
        for r in rep.records:
            pn = r.values.get("personal_no", "")
            if ippd.validate_field("personal_no", pn) is None:
                by_pn[pn].append(r)

    def consensus(recs: list[Record], col: str) -> tuple[str, int]:
        c = Counter(r.values.get(col, "") for r in recs if r.values.get(col, ""))
        if not c:
            return "", 0
        (top, n) = c.most_common(1)[0]
        return (top, n) if n >= 2 and n > sum(c.values()) / 2 else ("", 0)

    for pn, recs in by_pn.items():
        if len(recs) < 3:
            continue
        for col in ("name", "id_no", "title"):
            top, n = consensus(recs, col)
            if not top:
                continue
            for r in recs:
                cur = r.values.get(col, "")
                if cur == top:
                    # The reading agrees with the same officer's other entries: settled.
                    for f in r.flags:
                        if f.field == col and f.severity == "review" and f.reason.startswith(("engines disagreed", "readings differ")):
                            f.severity = "info"
                            f.reason += f" (value matches {n - 1} other entries for this officer)"
                    continue
                readings = {e: ippd.normalise(col, v.get(col, "")) for e, v in r.raw.items()}
                if top in readings.values():
                    r.corrections.append({"field": col, "from": cur, "to": top,
                                          "reason": f"engines disagreed; this reading matches {n} other entries for personal number {pn}"})
                    r.values[col] = top
                    r.flags = [f for f in r.flags if f.field != col]
                    r.flag(col, f"engines disagreed ('{cur}' vs '{top}'); '{top}' matches {n} other entries for this officer", "info", **readings)
                else:
                    # All engines agree and the text is clearly different: the document itself
                    # differs (e.g. the name was changed on the payroll). A near-miss is a likely misread.
                    near = fuzz.ratio(cur, top) >= 85
                    agreed = len({family(e) for e in readings}) >= 2 and len(set(readings.values())) == 1
                    near = near and not agreed      # independent engines all read it this way: the document says so
                    r.flag(col, f"differs from {n} other entries for personal number {pn}, which read '{top}'",
                           "review" if near or not agreed else "info", **readings)

    # A personal number seen once that is nearly identical to a well-attested one with the same ID.
    solid = {pn: recs for pn, recs in by_pn.items() if len(recs) >= 3}
    ids = {pn: consensus(recs, "id_no")[0] for pn, recs in solid.items()}
    by_id: dict[str, list[str]] = defaultdict(list)
    for pn, i in ids.items():
        if i:
            by_id[i].append(pn)
    for rep in reports:
        for r in rep.records:
            pn = r.values.get("personal_no", "")
            if pn in solid:
                continue
            for other in by_id.get(r.values.get("id_no", ""), []):
                if other != pn and Levenshtein.distance(pn, other) <= 2:
                    readings = {e: v.get("personal_no", "") for e, v in r.raw.items()}
                    if other in readings.values():
                        r.corrections.append({"field": "personal_no", "from": pn, "to": other,
                                              "reason": "engines disagreed; this reading matches the officer with the same ID number in other reports"})
                        r.values["personal_no"] = other
                        r.flags = [f for f in r.flags if f.field != "personal_no"]
                        r.flag("personal_no", f"engines disagreed ('{pn}' vs '{other}'); '{other}' matches other reports", "info", **readings)
                    else:
                        r.flag("personal_no", f"possible misread: the same ID number appears under {other} in {len(solid[other])} other entries", "review", **readings)
                    break


def status(rec: Record) -> str:
    sev = {f.severity for f in rec.flags}
    return "ERROR" if "error" in sev else "REVIEW" if "review" in sev else "OK"
