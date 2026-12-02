"""Document profile: GoK IPPD "Payroll by-product" deduction reports.

Layout (one report may run over several pages, each page repeats the header):

    GOVERNMENT OF KENYA - CIVIL SERVICE
    IPPD - Payroll by-product: <deduction> for the month of <Month>-<Year>
    Employer (vote):  <code>  <ministry>
        Personal No.  Officer's Name      ID / PP No.  Amount(Ksh)  Balance (Ksh)  Remarks
     1. 1977071412 Mr Joel Karanja Mwaura     0346151       500.00       1,500.00  Arrears
     ...
       13  Vote Totals:  22  Ministry of ...            18,700.00     206,106.00
    Printed November 23, 2005 - U22/1996001581/200511 Page 1

A profile turns one engine's words into rows; it does not decide which engine is right
(see reconcile.py) and it never changes what was read.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from rapidfuzz import fuzz, process

from ..layout import Line, group_lines
from ..models import PageOCR, Word

NAME = "ippd_payroll_byproduct"
COLUMNS = ["seq", "personal_no", "title", "name", "id_no", "amount", "balance", "remarks"]
LABELS = {"seq": "No.", "personal_no": "Personal No.", "title": "Title", "name": "Officer's Name",
          "id_no": "ID/PP No.", "amount": "Amount (Ksh)", "balance": "Balance (Ksh)", "remarks": "Remarks",
          "hand_note": "Pen marks / handwriting", "row": "Whole row"}
TEXT_COLUMNS = {"personal_no", "id_no"}          # identifiers: keep leading zeros
MONEY_COLUMNS = {"amount", "balance"}
TITLES = {"mr", "mrs", "miss", "ms", "dr", "prof", "eng", "rev", "hon", "sr", "fr", "md"}
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]
KNOWN_REMARKS = {"", "Arrears"}

_DIGITISH = re.compile(r"\d")
_PN_RUN = re.compile(r"(?<!\d)\d{9,10}(?!\d)")
_SEQ = re.compile(r"^(\d{1,3})[.,:;]?$")
_SEQ_GLUED = re.compile(r"^(\d{1,3})[.,:;](\d{9,10})$")


@dataclass
class Anchors:
    """Column positions taken from the printed header row of the page."""
    id_right: float
    amount_x0: float
    amount_right: float
    balance_x0: float
    balance_right: float
    remarks_x0: float
    has_balance: bool = True

    @property
    def id_amount(self) -> float:
        return self.id_right + 0.2 * (self.amount_right - self.id_right)

    @property
    def amount_balance(self) -> float:
        if not self.has_balance:
            return self.balance_x0
        return (self.amount_right + self.balance_x0) / 2

    @property
    def balance_remarks(self) -> float:
        if not self.has_balance:
            return self.balance_x0
        return (self.balance_right + self.remarks_x0) / 2


@dataclass
class RowRead:
    y0: float
    y1: float
    values: dict[str, str]
    conf: dict[str, float]
    text: str = ""
    extra: str = ""     # stray marks read inside the printed columns
    note: str = ""      # text read where only handwriting can be (beside the row)


@dataclass
class PageRead:
    """What one engine saw on one page, structured."""
    engine: str
    page: int
    matched: bool = False
    meta: dict[str, str] = field(default_factory=dict)
    rows: list[RowRead] = field(default_factory=list)
    totals: dict[str, str] = field(default_factory=dict)
    unparsed: list[dict] = field(default_factory=list)
    anchors: Anchors | None = None


# ---------------------------------------------------------------- value helpers

_MONEY = re.compile(r"(?<![\d,.])(\d{1,3}(?:\s?[,.;]\s?\d{3})*)\s?[.:;,·']\s?(\d{2})(?!\d)")


def parse_money(text: str) -> Decimal | None:
    """'1,400.00' -> Decimal. Tolerates OCR artefacts that do not change the amount:
    spaces ('22 ,000.00'), a misread decimal point ('1,400:00') and specks or pen marks
    stuck to either end ('300.00-'). Returns None unless exactly one amount is present."""
    t = (text or "").strip()
    found = _MONEY.findall(t)
    if len(found) != 1:
        return None
    rest = _MONEY.sub("", t)
    if re.search(r"[A-Za-z0-9]", rest):
        return None                     # other characters that could be digits: not safe
    whole = re.sub(r"\D", "", found[0][0])
    try:
        return Decimal(f"{whole}.{found[0][1]}")
    except InvalidOperation:
        return None


def money_text(text: str) -> str:
    """Canonical text for a money cell; unparseable text is returned untouched."""
    d = parse_money(text)
    return f"{d:,.2f}" if d is not None else (text or "").strip()


def normalise(col: str, text: str) -> str:
    """Form used to decide whether two engines read 'the same thing'."""
    t = re.sub(r"\s+", " ", text or "").strip()
    if col in MONEY_COLUMNS:
        return money_text(t)
    if col in TEXT_COLUMNS or col == "seq":
        return t.replace(" ", "")
    if col == "title":
        return t.rstrip(".").capitalize()
    return t


def validate_field(col: str, text: str) -> str | None:
    """Return a problem description, or None if the value fits the column's rules."""
    t = text.strip()
    if col == "personal_no":
        if not re.fullmatch(r"\d{10}", t):
            return "personal number is not 10 digits"
        if t[:2] not in ("19", "20"):
            return "personal number does not start with 19 or 20"
    elif col == "id_no":
        if not t:
            return "ID/PP number missing"
        if not re.fullmatch(r"\d{5,10}", t):
            return "ID/PP number is not 5-10 digits"
    elif col == "amount":
        if not t:
            return "amount missing"
        if parse_money(t) is None:
            return "amount is not a valid money value"
    elif col == "balance":
        if t and parse_money(t) is None:
            return "balance is not a valid money value"
    elif col == "name":
        if not t:
            return "name missing"
        if re.search(r"[^A-Za-z' .\-]", t):
            return "name contains unexpected characters"
        if len(t.split()) < 2:
            return "name has fewer than two parts"
    elif col == "title":
        if t and t.rstrip(".").lower() not in TITLES:
            return "unrecognised title"
    elif col == "remarks":
        if t not in KNOWN_REMARKS:
            return "unexpected text in remarks (possibly a handwritten note)"
    return None


# ---------------------------------------------------------------- page parsing

def _find_header(lines: list[Line]) -> tuple[int, Anchors] | None:
    for i, ln in enumerate(lines):
        low = ln.text.lower()
        if "amount" not in low or not ("personal" in low or "name" in low or "balance" in low or "remark" in low):
            continue
        ws = ln.words
        amt = next((w for w in ws if "amount" in w.text.lower()), None)
        bal_i = next((k for k, w in enumerate(ws) if "balance" in w.text.lower()), None)
        rem = next((w for w in ws if "remark" in w.text.lower()), None)
        if amt is None:
            continue
        if bal_i is None:
            # Some deductions (e.g. Electricity/Water) are printed without a Balance column.
            if rem is None:
                continue
            bal_x0 = bal_right = (amt.x1 + rem.x0) / 2 if rem.x0 - amt.x1 < 1.2 * (amt.x1 - amt.x0) else rem.x0 - 0.2 * (amt.x1 - amt.x0)
            has_balance = False
        else:
            bal = ws[bal_i]
            bal_x0, bal_right, has_balance = bal.x0, bal.x1, True
            if "ksh" not in bal.text.lower() and bal_i + 1 < len(ws) and "ksh" in ws[bal_i + 1].text.lower():
                bal_right = ws[bal_i + 1].x1
        before = [w for w in ws if w.x1 <= amt.x0 + 2]
        idw = [w for w in before if re.search(r"pp|no\.?$|^[i1l]d", w.text.lower()) and w.cx > ln.words[0].x0
               + 0.35 * (amt.x0 - ln.words[0].x0)]
        id_right = max((w.x1 for w in idw), default=amt.x0 - 0.3 * (amt.x1 - amt.x0))
        rem_x0 = rem.x0 if rem is not None else bal_right + 0.15 * (bal_right - bal_x0)
        return i, Anchors(id_right, amt.x0, amt.x1, bal_x0, bal_right, rem_x0, has_balance)
    return None


def _join(words: list[Word]) -> tuple[str, float]:
    if not words:
        return "", 1.0
    return " ".join(w.text for w in words), min(w.conf for w in words)


def _is_digit_token(t: str, min_len: int = 5) -> bool:
    core = re.sub(r"[^\w]", "", t)
    return len(core) >= min_len and sum(c.isdigit() for c in core) >= 0.7 * len(core)


def _parse_row(ln: Line, a: Anchors) -> RowRead | None:
    left = [w for w in ln.words if w.cx < a.id_amount]
    amount = [w for w in ln.words if a.id_amount <= w.cx < a.amount_balance]
    balance = [w for w in ln.words if a.amount_balance <= w.cx < a.balance_remarks]
    remarks = [w for w in ln.words if w.cx >= a.balance_remarks]

    has_pn = any(_PN_RUN.search(w.text) for w in left[:4]) or any(_is_digit_token(w.text, 8) for w in left[:3])
    has_amount = parse_money(" ".join(w.text for w in amount if _DIGITISH.search(w.text))) is not None
    words_left = sum(1 for w in left if re.search(r"[A-Za-z]{2,}", w.text))
    if not (has_pn and (has_amount or words_left >= 2)) and not (has_amount and words_left >= 2 and len(left) >= 4):
        return None

    vals: dict[str, str] = {c: "" for c in COLUMNS}
    conf: dict[str, float] = {c: 1.0 for c in COLUMNS}

    alnum = re.compile(r"[A-Za-z0-9]")
    extra: list[str] = []

    # ID/PP number: the last number-like token before the amount column. Anything after it
    # in that zone is a pen tick or speck, reported as "extra marks", never as data.
    id_words: list[Word] = []
    k = next((i for i in range(len(left) - 1, 0, -1) if _is_digit_token(left[i].text)
              and left[i].x1 > a.id_right - 0.5 * (a.id_right - left[0].x0)), None)
    if k is not None:
        extra += [w.text for w in left[k + 1:] if alnum.search(w.text)]
        id_words, left = [left[k]], left[:k]
    vals["id_no"], conf["id_no"] = _join(id_words)
    vals["id_no"] = vals["id_no"].replace(" ", "").strip(".,;:")

    # Personal number: the first 9-10 digit run. Ticks and pen strokes often touch the
    # printed row counter in front of it, so whatever precedes the number is the counter.
    k = next((i for i, w in enumerate(left) if _PN_RUN.search(w.text)), None)
    if k is None:
        k = next((i for i, w in enumerate(left[:3]) if _is_digit_token(w.text, 8)), None)
        run = left[k].text.strip(".,;:") if k is not None else ""
        tail = ""
    else:
        m = _PN_RUN.search(left[k].text)
        run, tail = m.group(0), left[k].text[m.end():].strip(".,;:")
    if k is not None:
        pre = " ".join(w.text for w in left[:k]) + " " + (left[k].text[:left[k].text.find(run)] if run else "")
        m = re.fullmatch(r"\D*(\d{1,3})\D*", pre.strip())
        if m:
            vals["seq"] = m.group(1)
            conf["seq"] = min((w.conf for w in left[:k]), default=left[k].conf)
        vals["personal_no"], conf["personal_no"] = run, left[k].conf
        left = left[k + 1:]
        if tail and alnum.search(tail):
            extra.append(tail)
    if left and len(left[0].text) <= 6 and re.sub(r"[^A-Za-z]", "", left[0].text).lower() in TITLES:
        vals["title"], conf["title"] = re.sub(r"[^A-Za-z]", "", left[0].text), left[0].conf
        left.pop(0)
    # A title printed tight against the name is sometimes read as one word ("MrLawrence").
    if left:
        m = re.match(r"(Mrs|Miss|Mr|Ms|Dr|Prof)(?=[A-Z][a-z])", left[0].text)
        if m:
            if not vals["title"]:
                vals["title"], conf["title"] = m.group(1), left[0].conf
            w0 = left[0]
            left[0] = Word(w0.text[m.end():], w0.x0, w0.y0, w0.x1, w0.y1, w0.conf)
        elif vals["title"] and len(left) > 1 and re.sub(r"[^A-Za-z]", "", left[0].text).lower() in TITLES:
            left.pop(0)                 # the title read twice
    letters = re.compile(r"[A-Za-z]")
    while left and not letters.search(left[0].text):
        left.pop(0)
    while left and not letters.search(left[-1].text):
        left.pop()
    vals["name"], conf["name"] = _join(left)

    note: list[str] = []
    for col, ws in (("amount", amount), ("balance", balance)):
        if any(_DIGITISH.search(w.text) for w in ws):
            ws = [w for w in ws if _DIGITISH.search(w.text)]
        else:
            ws = [w for w in ws if alnum.search(w.text)]
        raw, c = _join(ws)
        if col == "balance" and raw and parse_money(raw) is None and not re.search(r"\d[\d,.:; ]{2,}\d", raw):
            # Words in the balance column are not a balance: they are a handwritten note
            # written beside the row. Report it as a note instead of inventing a number.
            note.append(raw)
            raw, c = "", 1.0
        vals[col], conf[col] = money_text(raw), c
    rem = [w for w in remarks if alnum.search(w.text)]
    keep = [w for w in rem if fuzz.ratio(re.sub(r"[^a-z]", "", w.text.lower()), "arrears") >= 70]
    note += [w.text for w in rem if w not in keep]
    raw, c = _join(keep)
    vals["remarks"], conf["remarks"] = raw.strip(), c
    return RowRead(ln.y0, ln.y1, vals, conf, ln.text, " ".join(extra), " ".join(note))


_TITLE_RE = re.compile(r"by.?product\s*[:;.]?\s*(.+?)\s+for\s+the\s+month\s+of\s*(.+)$", re.I)
_EMPLOYER_RE = re.compile(r"\(vote\)\s*[:;.]?\s*(\d+)\s+(.+)$", re.I)
_FOOTER_RE = re.compile(r"Printed\s+(.+?\d{4})\s*[-–—.]*\s*(\S.*?)\s*Page\s*(\d+)", re.I)


def _parse_month(text: str) -> tuple[str, str]:
    """'Decem ber-2005' -> ('December', '2005'). The month is matched against the twelve
    month names only; anything else is returned as read."""
    m = re.search(r"([A-Za-z][A-Za-z ]*?)\s*[-–—.:]?\s*((?:19|20)\d{2})", text)
    if not m:
        return text.strip(), ""
    word = m.group(1).replace(" ", "")
    hit = process.extractOne(word.capitalize(), MONTHS, scorer=fuzz.ratio)
    month = hit[0] if hit and hit[1] >= 80 else m.group(1).strip()
    return month, m.group(2)


def parse_page(ocr: PageOCR, fallback: Anchors | None = None) -> PageRead:
    out = PageRead(ocr.engine, ocr.page)
    lines = group_lines(ocr.words)
    head = _find_header(lines)
    top_text = " ".join(ln.text for ln in lines[:12])
    is_ippd = bool(re.search(r"by.?product|Employer\s*\(vote\)|IPP[DO0]", top_text, re.I))
    if head is None and not (is_ippd and fallback is not None):
        return out
    out.matched = True
    if head is not None:
        hi, anchors = head
    else:
        hi, anchors = -1, fallback
        for i, ln in enumerate(lines[:12]):
            if re.search(r"vote\)", ln.text, re.I):
                hi = i
    out.anchors = anchors

    for ln in lines[: max(hi, 0)]:
        t = ln.text
        m = _TITLE_RE.search(t)
        if m:
            out.meta["deduction"] = re.sub(r"\s+", " ", m.group(1)).strip()
            out.meta["month"], out.meta["year"] = _parse_month(m.group(2))
            out.meta["title_as_read"] = t.strip()
            continue
        m = _EMPLOYER_RE.search(t)
        if m:
            out.meta["vote"] = m.group(1)
            out.meta["employer"] = re.sub(r"\s+", " ", m.group(2)).strip()

    closed = False
    for ln in lines[hi + 1:]:
        t = ln.text
        m = _FOOTER_RE.search(t)
        if m:
            out.meta["printed"] = m.group(1).strip()
            out.meta["reference"] = m.group(2).strip(" -")
            out.meta["report_page"] = m.group(3)
            continue
        if re.search(r"vote\s*tota|tota[l1]s\s*:", t, re.I) and not closed:
            closed = True
            nums = re.findall(r"\d+", ln.words[0].text) if ln.words else []
            out.totals["count"] = nums[0] if nums else ""
            amt, _ = _join([w for w in ln.words if anchors.id_amount <= w.cx < anchors.amount_balance])
            bal, _ = _join([w for w in ln.words if anchors.amount_balance <= w.cx < anchors.balance_remarks])
            out.totals["amount"], out.totals["balance"] = money_text(amt), money_text(bal)
            out.totals["as_read"] = t.strip()
            continue
        if re.search(r"AUTHORI[SZ]ED\s+BY|CHECKED\s+BY|temporary reference copy", t, re.I):
            continue
        if re.match(r"\W*Pr[il1]n\w*\s+[A-Z][a-z]+\s+\d", t) or re.search(r"\dPage\b|/\d{6,}\S*Page", t):
            m = re.search(r"Page\s*(\d+)", t)
            if m:
                out.meta.setdefault("report_page", m.group(1))
            continue                      # footer line whose exact wording was misread
        row = None if closed else _parse_row(ln, anchors)
        if row is not None:
            out.rows.append(row)
        elif re.search(r"[A-Za-z0-9]{3,}", t):
            out.unparsed.append({"y": round(ln.y0), "text": t.strip(), "after_totals": closed})
    return out
