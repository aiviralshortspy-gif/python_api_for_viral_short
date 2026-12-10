import asyncio
import os
import shutil
import socket
import tempfile
from pathlib import Path
from typing import Optional

import cloudinary
import cloudinary.uploader
import yt_dlp
from fastapi import FastAPI, HTTPException, Query
from starlette.concurrency import run_in_threadpool

app = FastAPI(title="Simple Shorts to Cloudinary API")

cloudinary.config(
    cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key=os.getenv("CLOUDINARY_API_KEY"),
    api_secret=os.getenv("CLOUDINARY_API_SECRET"),
    secure=True,
)

# 512MB RAM को क्रैश होने से बचाने के लिए एक समय में केवल 1 डाउनलोड की अनुमति दें
download_lock = asyncio.Semaphore(1)


def get_cookies_file() -> Optional[str]:
    possible_paths = [
        "/etc/secrets/cookies.txt",
        "/opt/render/project/src/cookies.txt",
        "cookies.txt",
    ]
    for path in possible_paths:
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return path
    return None


def get_js_runtime() -> Optional[str]:
    if shutil.which("deno"):
        return "deno"
    if shutil.which("node"):
        return "node"
    return None


def is_pot_server_running(host: str = "127.0.0.1", port: int = 4416) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def download_and_upload(url: str) -> dict:
    if not all([
        os.getenv("CLOUDINARY_CLOUD_NAME"),
        os.getenv("CLOUDINARY_API_KEY"),
        os.getenv("CLOUDINARY_API_SECRET"),
    ]):
        raise RuntimeError("Cloudinary credentials are not set in Render Environment Variables.")

    temp_dir = tempfile.mkdtemp(prefix="short_")

    try:
        ydl_opts = {
            "format": "bv*+ba/b",
            "outtmpl": os.path.join(temp_dir, "%(id)s.%(ext)s"),
            "merge_output_format": "mp4",
            "noplaylist": True,
            "restrictfilenames": True,
            "socket_timeout": 25,
            "retries": 2,
            "fragment_retries": 2,
            "extractor_args": {
                "youtube": {
                    # 'tv' SABR से बचाता है और 'mweb' PO Token के साथ बैकअप देता है
                    "player_client": ["tv", "mweb"],
                },
                "youtubepot-bgutilhttp": {
                    "base_url": ["http://127.0.0.1:4416"],
                },
            },
        }

        runtime = get_js_runtime()
        if runtime:
            ydl_opts["js_runtimes"] = {runtime: {}}

        cookies_path = get_cookies_file()
        if cookies_path:
            temp_cookies = os.path.join(temp_dir, "cookies.txt")
            shutil.copyfile(cookies_path, temp_cookies)
            ydl_opts["cookiefile"] = temp_cookies

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)

        files = [
            f for f in Path(temp_dir).iterdir()
            if f.is_file()
            and f.name != "cookies.txt"
            and not f.name.endswith((".part", ".ytdl"))
        ]
        if not files:
            raise RuntimeError("Downloaded video file not found.")

        video_path = str(files[0])

        upload_result = cloudinary.uploader.upload_large(
            video_path,
            resource_type="video",
            folder="youtube_shorts",
            chunk_size=6_000_000,
        )

        return {
            "success": True,
            "title": info.get("title"),
            "video_id": info.get("id"),
            "video_url": upload_result["secure_url"],
            "public_id": upload_result["public_id"],
            "duration": upload_result.get("duration"),
        }

    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


@app.get("/")
def home():
    return {
        "status": "running",
        "message": "Shorts to Cloudinary API is live!",
        "ffmpeg_installed": shutil.which("ffmpeg") is not None,
        "js_runtime": get_js_runtime(),
        "pot_server_running": is_pot_server_running(),
        "cookies_loaded": get_cookies_file() is not None,
    }


@app.get("/download")
async def download_short(url: str = Query(..., description="YouTube Shorts URL")):
    if download_lock.locked():
        raise HTTPException(
            status_code=429,
            detail="Another download is currently in progress. Please wait 5 seconds and retry.",
        )

    async with download_lock:
        try:
            result = await run_in_threadpool(download_and_upload, url)
            return result
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))
