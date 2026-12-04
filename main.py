import os
import shutil
import tempfile
from pathlib import Path
from typing import Optional

import cloudinary
import cloudinary.uploader
import yt_dlp
from fastapi import FastAPI, HTTPException, Query
from starlette.concurrency import run_in_threadpool

app = FastAPI(title="Simple Shorts to Cloudinary API")

# Cloudinary कॉन्फ़िगरेशन (Render Environment Variables से लेगा)
cloudinary.config(
    cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key=os.getenv("CLOUDINARY_API_KEY"),
    api_secret=os.getenv("CLOUDINARY_API_SECRET"),
    secure=True,
)


def get_cookies_file() -> Optional[str]:
    """Render की Secret File या लोकल cookies.txt का पाथ खोजता है।"""
    possible_paths = [
        "/etc/secrets/cookies.txt",
        "cookies.txt",
    ]
    for path in possible_paths:
        if os.path.exists(path):
            return path
    return None


def download_and_upload(url: str) -> dict:
    # 1. Cloudinary क्रेडेंशियल जाँचें
    if not all([
        os.getenv("CLOUDINARY_CLOUD_NAME"),
        os.getenv("CLOUDINARY_API_KEY"),
        os.getenv("CLOUDINARY_API_SECRET"),
    ]):
        raise RuntimeError("Cloudinary credentials are not set in Render Environment Variables.")

    temp_dir = tempfile.mkdtemp(prefix="short_")

    try:
        # 2. yt-dlp विकल्प सेट करें
        ydl_opts = {
            "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
            "outtmpl": os.path.join(temp_dir, "%(id)s.%(ext)s"),
            "merge_output_format": "mp4",
            "noplaylist": True,
            "restrictfilenames": True,
        }

        # यदि cookies.txt उपलब्ध है, तो उसे temp_dir में कॉपी करके उपयोग करें
        # (क्योंकि Render का /etc/secrets फ़ोल्डर read-only होता है)
        cookies_path = get_cookies_file()
        if cookies_path:
            temp_cookies = os.path.join(temp_dir, "cookies.txt")
            shutil.copyfile(cookies_path, temp_cookies)
            ydl_opts["cookiefile"] = temp_cookies

        # 3. YouTube Short डाउनलोड करें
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

        # 4. Cloudinary पर अपलोड करें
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
        # 5. सर्वर से टेम्परेरी फ़ाइलें साफ़ करें
        shutil.rmtree(temp_dir, ignore_errors=True)


# होम रूट: सर्वर, FFmpeg, Deno और Cookies की स्थिति जाँचने के लिए
@app.get("/")
def home():
    return {
        "status": "running",
        "message": "Shorts to Cloudinary API is live!",
        "ffmpeg_installed": shutil.which("ffmpeg") is not None,
        "deno_installed": shutil.which("deno") is not None,
        "cookies_loaded": get_cookies_file() is not None,
    }


# डाउनलोड रूट: YouTube Shorts URL देने पर Cloudinary लिंक लौटाएगा
@app.get("/download")
async def download_short(url: str = Query(..., description="YouTube Shorts URL")):
    try:
        result = await run_in_threadpool(download_and_upload, url)
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
