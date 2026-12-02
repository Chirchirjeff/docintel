"""Minimal HTTP API: upload documents, poll the job, download the workbook.

    uvicorn docintel.api:app --port 8000        then open http://localhost:8000

Jobs run one at a time in a background thread (OCR is CPU-bound and this machine is
small). There is no authentication yet: bind to localhost only.
"""
from __future__ import annotations

import json
import os
import queue
import re
import threading
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse

from . import ingest
from .excel import write_workbook
from .pipeline import run

DATA = Path(os.environ.get("DOCINTEL_DATA", "data")).resolve()
MAX_BYTES = int(os.environ.get("DOCINTEL_MAX_UPLOAD_MB", "200")) * 1024 * 1024
MAGIC = {".pdf": (b"%PDF",), ".png": (b"\x89PNG",), ".jpg": (b"\xff\xd8",), ".jpeg": (b"\xff\xd8",),
         ".tif": (b"II*\x00", b"MM\x00*"), ".tiff": (b"II*\x00", b"MM\x00*")}

app = FastAPI(title="DocIntel", version="0.1.0")
JOBS: dict[str, dict] = {}
_queue: "queue.Queue[str]" = queue.Queue()


def _job_dir(job_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise HTTPException(404, "unknown job")
    return DATA / "jobs" / job_id


def _save_state(job_id: str) -> None:
    (_job_dir(job_id) / "job.json").write_text(json.dumps(JOBS[job_id], indent=1))


def _worker() -> None:
    while True:
        job_id = _queue.get()
        job = JOBS[job_id]
        d = _job_dir(job_id)
        try:
            job.update(status="processing", stage="starting")
            files = sorted((d / "uploads").iterdir())

            def progress(msg: str) -> None:
                job["stage"] = msg

            engines = [e for e in os.environ.get("DOCINTEL_ENGINES", "").split(",") if e] or None
            res = run(files, d / "work", engines, progress=progress)
            job["stage"] = "writing Excel"
            summary = write_workbook(res, d / "result.xlsx")
            (d / "result.json").write_text(json.dumps(res.to_json(), indent=1, default=str))
            job.update(status="needs_review" if summary["REVIEW"] or summary["ERROR"] or summary["other_pages"] else "completed",
                       stage="done", summary=summary, engines=res.run["engines"], seconds=res.run["seconds_total"])
        except Exception as e:  # report the failure instead of losing the job
            job.update(status="failed", stage="failed", error=f"{type(e).__name__}: {e}")
        finally:
            job["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _save_state(job_id)
            _queue.task_done()


threading.Thread(target=_worker, daemon=True).start()


def _restore() -> None:
    """Reload job history from disk so results survive a restart."""
    for f in (DATA / "jobs").glob("*/job.json"):
        job = json.loads(f.read_text())
        if job.get("status") in ("queued", "processing"):
            job.update(status="failed", error="server restarted while the job was running")
        JOBS[job["id"]] = job


_restore()


@app.post("/jobs")
async def create_job(files: list[UploadFile] = File(...)) -> dict:
    job_id = uuid.uuid4().hex
    up = _job_dir(job_id) / "uploads"
    up.mkdir(parents=True)
    names = []
    for i, f in enumerate(files):
        ext = Path(f.filename or "").suffix.lower()
        if ext not in ingest.SUPPORTED or ext not in MAGIC:
            raise HTTPException(415, f"{f.filename}: unsupported file type")
        data = await f.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise HTTPException(413, f"{f.filename}: file too large")
        if not data.startswith(MAGIC[ext]):
            raise HTTPException(415, f"{f.filename}: content does not match its extension")
        safe = re.sub(r"[^A-Za-z0-9._ -]", "_", Path(f.filename).name)[:120] or f"file{i}{ext}"
        (up / f"{i:03d}_{safe}").write_bytes(data)
        names.append(safe)
    JOBS[job_id] = {"id": job_id, "status": "queued", "stage": "waiting", "files": names,
                    "created": time.strftime("%Y-%m-%d %H:%M:%S")}
    _save_state(job_id)
    _queue.put(job_id)
    return JOBS[job_id]


@app.get("/jobs")
def list_jobs() -> list[dict]:
    return sorted(JOBS.values(), key=lambda j: j["created"], reverse=True)


@app.get("/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    _job_dir(job_id)
    if job_id not in JOBS:
        raise HTTPException(404, "unknown job")
    return JOBS[job_id]


@app.get("/jobs/{job_id}/excel")
def get_excel(job_id: str) -> FileResponse:
    f = _job_dir(job_id) / "result.xlsx"
    if not f.exists():
        raise HTTPException(404, "no result yet")
    return FileResponse(f, filename=f"docintel-{job_id[:8]}.xlsx",
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@app.get("/jobs/{job_id}/json")
def get_json(job_id: str) -> FileResponse:
    f = _job_dir(job_id) / "result.json"
    if not f.exists():
        raise HTTPException(404, "no result yet")
    return FileResponse(f, media_type="application/json")


@app.get("/", response_class=HTMLResponse)
def home() -> str:
    return _PAGE


_PAGE = """<!doctype html><meta charset=utf-8><title>DocIntel</title>
<meta name=viewport content="width=device-width,initial-scale=1">
<style>body{font:15px system-ui,sans-serif;max-width:860px;margin:32px auto;padding:0 16px;color:#1b1f24}
h1{font-size:22px}form{border:2px dashed #9aa4b2;border-radius:8px;padding:24px;margin:16px 0}
button{font:inherit;padding:8px 16px;border-radius:6px;border:0;background:#1f3864;color:#fff;cursor:pointer}
table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:8px;border-bottom:1px solid #e3e6ea;vertical-align:top}
.s{font-weight:600}.completed{color:#1a7f37}.needs_review{color:#9a6700}.failed{color:#cf222e}small{color:#57606a}</style>
<h1>DocIntel</h1><p>Upload scanned PDFs or images. Each job produces an Excel workbook with the data, the totals check and a review list.</p>
<form id=f><input type=file name=files multiple accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff" required> <button>Process</button> <small id=m></small></form>
<table><thead><tr><th>Files<th>Status<th>Result</thead><tbody id=t></tbody></table>
<script>
const t=document.getElementById('t'),m=document.getElementById('m');
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
async function load(){const js=await (await fetch('/jobs')).json();t.innerHTML=js.map(j=>{const s=j.summary;
return `<tr><td>${j.files.map(esc).join('<br>')}<br><small>${esc(j.created)}</small><td><span class="s ${esc(j.status)}">${esc(j.status.replace('_',' '))}</span><br><small>${esc(j.error||j.stage)}</small>
<td>${s?`${s.rows} rows, ${s.OK} OK, ${s.REVIEW+s.ERROR} to check<br>${s.reports_balanced}/${s.reports} reports balanced<br><a href="/jobs/${j.id}/excel">Download Excel</a>`:''}`}).join('')}
document.getElementById('f').onsubmit=async e=>{e.preventDefault();m.textContent='uploading...';
const r=await fetch('/jobs',{method:'POST',body:new FormData(e.target)});m.textContent=r.ok?'':(await r.json()).detail;e.target.reset();load()};
load();setInterval(load,3000);
</script>"""
