import os
import re
import uuid
import shutil
import tempfile
import traceback
from pathlib import Path
from urllib.parse import urlparse

import cloudinary
import cloudinary.uploader
import httpx
import yt_dlp

from fastapi import (
    FastAPI,
    UploadFile,
    File,
    Form,
    Header,
    HTTPException,
    BackgroundTasks
)
from starlette.concurrency import run_in_threadpool


app = FastAPI(
    title="Python Video Processing API",
    description="Imports authorized Shorts, uploads videos to Cloudinary",
    version="2.1.0"
)


# --------------------------------
# Environment configuration
# --------------------------------

API_TOKEN = os.getenv("PYTHON_API_TOKEN")
NODE_CALLBACK_URL = os.getenv("NODE_CALLBACK_URL")
NODE_CALLBACK_SECRET = os.getenv("NODE_CALLBACK_SECRET")
YOUTUBE_COOKIES_PATH = os.getenv("YOUTUBE_COOKIES_PATH", "cookies.txt")

MAX_FILE_SIZE = 500 * 1024 * 1024

# In-memory job tracking
jobs = {}


# --------------------------------
# Cloudinary configuration
# --------------------------------

cloudinary.config(
    cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key=os.getenv("CLOUDINARY_API_KEY"),
    api_secret=os.getenv("CLOUDINARY_API_SECRET"),
    secure=True
)


# --------------------------------
# Authentication and validation
# --------------------------------

def verify_authorization_header(authorization: str | None):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail="Bearer token required"
        )
    token = authorization[7:]
    if not API_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="API authentication is not configured"
        )
    if token != API_TOKEN:
        raise HTTPException(
            status_code=401,
            detail="Invalid API token"
        )


def validate_job_id(job_id: str):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", job_id):
        raise HTTPException(
            status_code=400,
            detail="Invalid job ID"
        )


def validate_youtube_url(url: str):
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()

    allowed_hosts = (
        host == "youtube.com"
        or host.endswith(".youtube.com")
        or host == "youtu.be"
    )

    if parsed.scheme not in ("http", "https") or not allowed_hosts:
        raise HTTPException(
            status_code=400,
            detail="Only YouTube URLs are accepted"
        )


# --------------------------------
# Home and health APIs
# --------------------------------

@app.get("/")
def home():
    return {
        "success": True,
        "service": "Python Video Processing API",
        "version": "2.1.0",
        "status": "running",
        "ffmpeg_available": shutil.which("ffmpeg") is not None,
        "deno_available": shutil.which("deno") is not None
    }


@app.get("/health")
def health():
    return {"status": "healthy"}


# --------------------------------
# Cloudinary upload
# --------------------------------

def upload_to_cloudinary(file_path: str, job_id: str):
    result = cloudinary.uploader.upload_large(
        file_path,
        resource_type="video",
        folder="generated_videos",
        public_id=job_id,
        chunk_size=6_000_000,
        overwrite=True
    )

    return {
        "video_url": result["secure_url"],
        "public_id": result["public_id"],
        "format": result.get("format"),
        "bytes": result.get("bytes")
    }


# --------------------------------
# Notify Node.js
# --------------------------------

async def notify_node(payload: dict):
    if not NODE_CALLBACK_URL:
        return

    headers = {}
    if NODE_CALLBACK_SECRET:
        headers["X-Callback-Secret"] = NODE_CALLBACK_SECRET

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            NODE_CALLBACK_URL,
            json=payload,
            headers=headers
        )
        response.raise_for_status()


async def send_callback(payload: dict):
    try:
        await notify_node(payload)
    except Exception as error:
        print("Node callback failed:", error)


# --------------------------------
# YouTube authorized video downloader
# --------------------------------

def download_authorized_short(url: str, output_dir: str, job_id: str):
    ydl_opts = {
        "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "outtmpl": os.path.join(output_dir, f"{job_id}.%(ext)s"),
        "merge_output_format": "mp4",
        "noplaylist": True,
        "restrictfilenames": True,
        "verbose": True
    }

    # यदि सर्वर पर cookies.txt मौजूद है तो उसका उपयोग करें
    if os.path.exists(YOUTUBE_COOKIES_PATH):
        ydl_opts["cookiefile"] = YOUTUBE_COOKIES_PATH

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)

    # डाउनलोड हुई फ़ाइल खोजें
    files = [
        path for path in Path(output_dir).iterdir()
        if path.is_file() and not path.name.endswith((".part", ".ytdl"))
    ]

    if not files:
        raise RuntimeError("Downloaded video file not found")

    video_path = str(files[0])

    return {
        "file_path": video_path,
        "title": info.get("title"),
        "source_id": info.get("id")
    }


# --------------------------------
# Background Tasks
# --------------------------------

async def process_import_job(job_id: str, url: str):
    temp_dir = tempfile.mkdtemp(prefix=f"short_{job_id}_")

    try:
        jobs[job_id]["status"] = "downloading"

        download_result = await run_in_threadpool(
            download_authorized_short,
            url,
            temp_dir,
            job_id
        )

        jobs[job_id].update({
            "status": "uploading",
            "title": download_result["title"],
            "source_id": download_result["source_id"]
        })

        upload_result = await run_in_threadpool(
            upload_to_cloudinary,
            download_result["file_path"],
            job_id
        )

        jobs[job_id].update({
            "status": "completed",
            **upload_result
        })

        await send_callback({
            "job_id": job_id,
            "status": "completed",
            "title": download_result["title"],
            **upload_result
        })

    except Exception as error:
        error_msg = str(error)
        print(f"Job {job_id} failed:\n{traceback.format_exc()}")

        jobs[job_id].update({
            "status": "failed",
            "error": error_msg
        })

        await send_callback({
            "job_id": job_id,
            "status": "failed",
            "error": error_msg
        })

    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


async def process_local_upload_job(job_id: str, temp_dir: str, file_path: str, filename: str):
    try:
        jobs[job_id]["status"] = "uploading"

        upload_result = await run_in_threadpool(
            upload_to_cloudinary,
            file_path,
            job_id
        )

        jobs[job_id].update({
            "status": "completed",
            "title": filename,
            **upload_result
        })

        await send_callback({
            "job_id": job_id,
            "status": "completed",
            "title": filename,
            **upload_result
        })

    except Exception as error:
        error_msg = str(error)
        print(f"Upload job {job_id} failed:\n{traceback.format_exc()}")

        jobs[job_id].update({
            "status": "failed",
            "error": error_msg
        })

        await send_callback({
            "job_id": job_id,
            "status": "failed",
            "error": error_msg
        })

    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


# --------------------------------
# API Endpoints
# --------------------------------

@app.get("/api/jobs/{job_id}")
def get_job_status(job_id: str, authorization: str = Header(None)):
    verify_authorization_header(authorization)
    validate_job_id(job_id)

    if job_id not in jobs:
        raise HTTPException(status_code=404, detail="Job not found")

    return jobs[job_id]


@app.post("/api/import-short", status_code=202)
async def import_short(
    background_tasks: BackgroundTasks,
    url: str = Form(...),
    rights_confirmed: bool = Form(False),
    job_id: str = Form(None),
    authorization: str = Header(None)
):
    verify_authorization_header(authorization)

    if not rights_confirmed:
        raise HTTPException(
            status_code=400,
            detail="Confirm that you own or have permission to use this video"
        )

    validate_youtube_url(url)

    job_id = job_id or str(uuid.uuid4())
    validate_job_id(job_id)

    if job_id in jobs:
        raise HTTPException(
            status_code=409,
            detail="Job ID already exists"
        )

    jobs[job_id] = {
        "job_id": job_id,
        "status": "queued",
        "source_url": url,
        "video_url": None
    }

    background_tasks.add_task(process_import_job, job_id, url)

    return {
        "success": True,
        "job_id": job_id,
        "status": "queued",
        "message": "Authorized video import started"
    }


@app.post("/api/process", status_code=202)
async def process_request(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    job_id: str = Form(None),
    authorization: str = Header(None)
):
    verify_authorization_header(authorization)

    job_id = job_id or str(uuid.uuid4())
    validate_job_id(job_id)

    if job_id in jobs:
        raise HTTPException(
            status_code=409,
            detail="Job ID already exists"
        )

    temp_dir = tempfile.mkdtemp(prefix=f"upload_{job_id}_")
    safe_filename = os.path.basename(file.filename or f"{job_id}.mp4")
    file_path = os.path.join(temp_dir, safe_filename)

    try:
