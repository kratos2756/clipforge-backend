"""HTTP API. Run: uvicorn app:app --host 0.0.0.0 --port 8000"""
import os, re, threading, uuid
from pathlib import Path
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import pipeline

DATA = Path(os.getenv("DATA_DIR", "data")) / "jobs"
DATA.mkdir(parents=True, exist_ok=True)
ALLOWED = re.compile(r"^https://([a-z0-9-]+\.)*(youtube\.com|youtu\.be|vimeo\.com|twitch\.tv|kick\.com)/", re.I)
MAX_UPLOAD = int(os.getenv("MAX_UPLOAD_MB", "300")) * 1024 * 1024
EXTS = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}
slots = threading.Semaphore(int(os.getenv("MAX_PARALLEL_JOBS", "1")))
jobs = {}   # in-memory: swap for a database (Postgres/Redis) before real users

app = FastAPI(title="Clipforge API")
app.add_middleware(CORSMiddleware, allow_origins=os.getenv("CORS_ORIGINS", "*").split(","),
                   allow_methods=["*"], allow_headers=["*"])
app.mount("/files", StaticFiles(directory=DATA), name="files")


class JobIn(BaseModel):
    url: str
    clips: int = 4


def work(job_id, url, n, local_file=None):
    job = jobs[job_id]
    with slots:
        try:
            job["status"] = "processing"
            clips = pipeline.process(url, DATA / job_id, n, lambda s: job.update(step=s), local_file)
            for c in clips:
                c["url"] = f"/files/{job_id}/{c['file']}"
            job.update(status="done", step="Done", clips=clips)
        except Exception as e:
            job.update(status="failed", step="Failed", error=str(e)[:500])


@app.post("/jobs", status_code=202)
def create_job(body: JobIn):
    if not ALLOWED.match(body.url.strip()):
        raise HTTPException(400, "Use an https link from YouTube, Vimeo, Twitch or Kick.")
    job_id = uuid.uuid4().hex[:12]
    jobs[job_id] = {"id": job_id, "status": "queued", "step": "Queued", "clips": [], "error": None}
    threading.Thread(target=work, args=(job_id, body.url.strip(), max(1, min(body.clips, 8))), daemon=True).start()
    return jobs[job_id]


@app.post("/jobs/upload", status_code=202)
async def upload_job(file: UploadFile = File(...), clips: int = Form(4)):
    ext = Path(file.filename or "").suffix.lower()
    if ext not in EXTS:
        raise HTTPException(400, "Upload an MP4, MOV, WEBM, MKV or M4V file.")
    job_id = uuid.uuid4().hex[:12]
    folder = DATA / job_id
    folder.mkdir(parents=True)
    dest, size, too_big = folder / f"upload{ext}", 0, False
    with open(dest, "wb") as f:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_UPLOAD:
                too_big = True
                break
            f.write(chunk)
    if too_big:
        dest.unlink(missing_ok=True)
        raise HTTPException(413, f"That file is larger than {MAX_UPLOAD // 1024 // 1024} MB.")
    jobs[job_id] = {"id": job_id, "status": "queued", "step": "Queued", "clips": [], "error": None}
    threading.Thread(target=work, args=(job_id, "", max(1, min(clips, 8)), dest), daemon=True).start()
    return jobs[job_id]


@app.get("/jobs/{job_id}")
def get_job(job_id: str):
    if job_id not in jobs:
        raise HTTPException(404, "Job not found")
    return jobs[job_id]


@app.get("/health")
def health():
    return {"ok": True}
