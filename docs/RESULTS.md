# Results on the Ministry of Housing samples (2026-12-01)

Input: `CO-PERATIVES 2004.pdf` (12 pages) and `CO-PERATIVES 2005.pdf` (46 pages): GoK IPPD payroll
by-product reports with pen notes, stamps and crossed-out rows. Output: `outputs/ministry_of_housing.xlsx`.

There is no hand-keyed ground truth yet. Accuracy is measured with the documents' own controls: every
report prints its row count and column totals, so a report is "balanced" when the extracted rows add
up to the printed totals exactly.

## Full run (PaddleOCR + Tesseract + Tesseract without lines + Adobe text layer)

| Measure | Result |
|---|---|
| Reports found | 44 |
| Reports balanced with their printed totals | 40 |
| Reports with pages missing from the scan | 2 (rows 1-57 not in the PDF: Dec 2004 and Feb 2005 Market Rate) |
| Reports that do not balance | 2 (each 300.00 short: a crossed-out row whose amount no engine could read) |
| Rows extracted | 1,669 |
| Rows passing every check | 1,603 (96.0%) |
| Rows flagged for review | 60 |
| Rows breaking a rule | 6 |
| Rows with pen marks / handwriting detected | see "Pen marks / handwriting" column |
| Automatic choices (logged in Audit) | 21 |
| Pages of unknown type | 1 (2004 page 9, a typed Co-operative College list) |
| Time | about 40 minutes, almost all PaddleOCR (about 40 s per page on a 2-core i7-6600U) |

## Without PaddleOCR (Tesseract x2 + Adobe text layer)

33 of 44 reports balanced, 1,562 rows passing every check, about 6.5 minutes.

## Adobe's Excel export on the same pages

Checked against rows this tool verified (report balanced, row clean), with `tools/compare_with_export.py`:

| | 2004 file | 2005 file |
|---|---|---|
| Verified rows compared | 291 | 1,248 |
| Row present somewhere in the export | 100% | 100% |
| Personal number in its own cell | 65.6% | 38.5% |
| ID number intact | 70.4% | 71.1% |
| ID number lost its leading zeros | 28.9% | 26.6% |
| Amount is a correct number | 97.9% | 98.8% |
| Row usable as-is (all three) | 45.7% | 34.2% |

Adobe's character recognition is mostly fine; its failures are structural: identifiers turned into
numbers (leading zeros lost), row number glued to the personal number, title split from or glued to
the name, tables spread over 36 to 91 sparse columns, and several rows merged into one cell.

## Known limits

- Crossed-out rows and rows under a stamp are the main source of flags. They are detected on colour
  scans only (the detection relies on ink colour).
- Handwritten notes are detected, not transcribed.
- "Balanced" proves the column sums, not each name. Names and IDs are checked by engine agreement
  and against the same officer's other entries.
- One document profile exists (IPPD payroll by-product). Other layouts fall back to a position-only table.
