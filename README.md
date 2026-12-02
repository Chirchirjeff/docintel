# DocIntel

Scanned documents (PDF / images) → cleaned pages → several independent OCR readings → reconstructed tables → validated data → Excel workbook with a review list.

It is built around one rule: **no value is invented**. Every value in the output was read from the page by at least one OCR engine; disagreements and rule violations are shown to a human with the scan of the row, never silently "fixed".

## Quick start

```bash
cd ~/Projects/DocIntel
source .venv/bin/activate          # Python 3.12 (see "Setup" to recreate it)

# Process files or a whole folder -> outputs/<name>.xlsx + .json
python -m docintel process samples/ministry_of_housing -o outputs --name ministry_of_housing

# Faster (no PaddleOCR): about 7 s per page on this laptop
python -m docintel process file.pdf -o outputs --engines tesseract,tesseract_nolines

# Web upload page + API on http://localhost:8000
uvicorn docintel.api:app --port 8000

pytest -q                          # tests
```

Options: `--engines` (comma list), `--pages 1-3,7`, `--preprocess none|light|strong`, `--no-text-layer`, `--no-images`.
OCR results are cached under `outputs/work/raw/`, so re-running after a code change takes seconds.

## What comes out

One workbook per run:

| Sheet | Content |
|---|---|
| **Records** | One row per table row, with the report it belongs to. Personal and ID numbers are text (leading zeros kept); amounts are numbers. Yellow = uncertain, red = breaks a rule, blue = engines disagreed but the value was settled. Hover a coloured cell for what each engine read. |
| **Reports** | One line per report: rows and totals printed on the document against rows and totals extracted. `BALANCED` means the extracted column adds up to the printed total exactly. |
| **Review** | Every value needing a human decision, with the reason, each engine's reading and a picture of that row from the scan. |
| **Audit** | Every disagreement between engines and every automatic choice, with all readings kept. |
| **Other pages** | Pages that are not a known report type, and text found outside the tables. |
| **About** | Run details and a legend. |

A `.json` file with the same data plus every engine's raw reading per cell is written next to it.

## How it works

1. **Ingest** (`ingest.py`): renders each page at 300 dpi with pypdfium2. If the PDF already has a text layer (e.g. from Adobe's OCR) it is read too and used as one more independent reading.
2. **Clean** (`preprocess.py`): deskew, remove coloured pen/stamp ink while protecting the printed characters underneath, flatten the background. Binarisation, denoising and sharpening exist but are off by default because they damage thin strokes. The original page is never modified.
3. **Read** (`engines/`): every engine implements `OCREngine.read(image) -> words with boxes and confidence`.
   - `paddleocr`: PP-OCRv5 mobile models.
   - `tesseract`: Tesseract 5.
   - `tesseract_nolines`: Tesseract after erasing pen strike-throughs and ruled lines.
   - `pdf_text_layer`: text already inside the PDF.
   - `cloud`: placeholder for a cloud vision reader (see "Adding the cloud reader").
4. **Structure** (`profiles/ippd.py`): a *profile* knows one document layout. The IPPD payroll by-product profile finds the header, takes column positions from the printed column titles, and splits each line into No., Personal No., Title, Name, ID/PP No., Amount, Balance, Remarks. Reports that run over several pages are joined; the "Vote Totals" line closes a report. Pages matching no profile go to "Other pages" as a position-only table.
5. **Reconcile** (`reconcile.py`): rows from the engines are aligned by position and text, then each cell is voted on. Engines that share a recogniser count as one voice.
6. **Validate** (`validate.py`):
   - field rules (10-digit personal number, money format, name characters, ...);
   - the report's own arithmetic: row count and column sums against the printed totals;
   - the batch as its own reference: the same officer appears month after month, so a name or ID that differs from that officer's other entries is flagged.
7. **Export** (`excel.py`).

### The two automatic choices

Both only ever select a reading that an engine actually produced for that cell, and both are logged in the Audit sheet:

- **Checksum**: engines disagree on amounts, and exactly one combination of their readings adds up to the printed total.
- **Consensus**: engines disagree on a name/ID/title, and one reading matches that officer's entries in the other reports.

## Results on the Ministry of Housing samples

See `docs/RESULTS.md`.

## Adding the cloud reader

`docintel/engines/cloud.py` is a stub. To add Gemini / Document AI / Azure:

1. Implement `read()` to send the page image and return `PageOCR` words with boxes.
2. Put the key in `.env` as `DOCINTEL_CLOUD_API_KEY` (copy `.env.example`; `.env` is git-ignored).
3. Add `cloud` to `--engines`. It becomes one more voice in the vote; nothing else changes.

Rules for any cloud reader: transcribe only (no "fixing" or inferring), "unreadable" is a valid answer, and free tiers are for anonymised test data only.

## Adding a document type

Copy `profiles/ippd.py`, change the header detection, the column list and `validate_field`, and try it in `pipeline.process_file` before the generic fallback. The pipeline, voting, validation flags and Excel export are shared.

## Setup from scratch

System packages: `tesseract-ocr`. Python 3.12 is required (PaddlePaddle has no build for 3.14, which is this machine's system Python):

```bash
python3 -m venv .bootstrap && .bootstrap/bin/pip install uv
.bootstrap/bin/uv venv --python 3.12 .venv
.bootstrap/bin/uv pip install --python .venv/bin/python -r requirements.txt
```

PaddleOCR downloads its two models (about 20 MB) to `~/.paddlex` on first use.

## Not built yet

- Cloud vision reader (stub only) and reading of handwriting. Handwritten notes are detected and flagged, not transcribed.
- Next.js review interface, authentication, PostgreSQL job store. The API is single-user, localhost only, with jobs on disk.
- Profiles for other document types.
- Measurement against hand-keyed ground truth (CER/WER). Accuracy is currently measured by the documents' own printed totals.
