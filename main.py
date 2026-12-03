
import os
import uuid
import shutil
import tempfile
import asyncio
from pathlib import Path

import cloudinary
import cloudinary.uploader
import httpx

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
    description="Processes authorized videos and stores them in Cloudinary",
    version="1.0.0"
)


# --------------------------------
# Environment configuration
# --------------------------------

API_TOKEN = os.getenv("PYTHON_API_TOKEN")
NODE_CALLBACK_URL = os.getenv("NODE_CALLBACK_URL")
NODE_CALLBACK_SECRET = os.getenv("NODE_CALLBACK_SECRET")

MAX_FILE_SIZE = 500 * 1024 * 1024  # 500 MB

# Initial job tracking (in-memory)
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
# Authentication
# --------------------------------

def verify_token(token):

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


# --------------------------------
# Health check
# --------------------------------

@app.get("/")
def home():

    return {
        "success": True,
        "service": "Python Video Processing API",
        "status": "running"
    }


@app.get("/health")
def health():

    return {"status": "healthy"}


# --------------------------------
# Upload to Cloudinary
# --------------------------------

def upload_to_cloudinary(file_path, job_id):

    result = cloudinary.uploader.upload_large(
        file_path,
        resource_type="video",
        folder="generated_videos",
        public_id=job_id,
        chunk_size=6_000_000,
        overwrite=False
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

async def notify_node(payload):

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


# --------------------------------
# Background processing
# --------------------------------

async def process_video(job_id, file_path):

    try:

        jobs[job_id]["status"] = "uploading"

        result = await run_in_threadpool(
            upload_to_cloudinary,
            file_path,
            job_id
        )

        jobs[job_id].update({
            "status": "completed",
            **result
        })

        try:
            await notify_node({
                "job_id": job_id,
                "status": "completed",
                **result
            })
        except Exception as callback_error:
            print("Node callback failed:", callback_error)

    except Exception as error:

        jobs[job_id].update({
            "status": "failed",
            "error": str(error)
        })

        try:
            await notify_node({
                "job_id": job_id,
                "status": "failed",
                "error": str(error)
            })
        except Exception as callback_error:
            print("Failure callback failed:", callback_error)

    finally:

        if os.path.exists(file_path):
            os.remove(file_path)


# --------------------------------
# Process video API
# --------------------------------

@app.post("/api/process", status_code=202)
async def process_request(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    job_id: str = Form(None),
    authorization: str = Header(None)
):

    # Authentication
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail="Bearer token required"
        )

    verify_token(authorization[7:])

    # Validate uploaded media type
    if not file.content_type or not file.content_type.startswith("video/"):
        raise HTTPException(
            status_code=400,
            detail="Only video files are accepted"
        )

    job_id = job_id or str(uuid.uuid4())

    if job_id in jobs:
        raise HTTPException(
            status_code=409,
            detail="Job ID already exists"
        )

    temp_path = None

    try:

        with tempfile.NamedTemporaryFile(
            suffix=".mp4",
            delete=False
        ) as temp_file:

            temp_path = temp_file.name
            total_size = 0

            while True:

                chunk = await file.read(1024 * 1024)

                if not chunk:
                    break

                total_size += len(chunk)

                if total_size > MAX_FILE_SIZE:
                    raise HTTPException(
                        status_code=413,
                        detail="Maximum video size is 500 MB"
                    )

                temp_file.write(chunk)

        if total_size == 0:
            raise HTTPException(
                status_code=400,
                detail="Empty video file"
            )

        jobs[job_id] = {
            "job_id": job_id,
            "status": "processing",
            "video_url": None
        }

        background_tasks.add_task(
            process_video,
            job_id,
            temp_path
        )

        temp_path = None

        return {
            "success": True,
            "job_id": job_id,
            "status": "processing",
            "message": "Video processing started"
        }

    finally:

        await file.close()

        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)


# --------------------------------
# Job status API
# --------------------------------

@app.get("/api/status/{job_id}")
def get_status(
    job_id: str,
    authorization: str = Header(None)
):

    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail="Bearer token required"
        )

    verify_token(authorization[7:])

    job = jobs.get(job_id)

    if not job:
        raise HTTPException(
            status_code=404,
            detail="Job not found"
        )

    return job
