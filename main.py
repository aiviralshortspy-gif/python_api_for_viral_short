# import os
# import shutil
# import tempfile
# from pathlib import Path
# from typing import Optional

# import cloudinary
# import cloudinary.uploader
# import yt_dlp
# from fastapi import FastAPI, HTTPException, Query
# from starlette.concurrency import run_in_threadpool

# app = FastAPI(title="Simple Shorts to Cloudinary API")

# cloudinary.config(
#     cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
#     api_key=os.getenv("CLOUDINARY_API_KEY"),
#     api_secret=os.getenv("CLOUDINARY_API_SECRET"),
#     secure=True,
# )


# def get_cookies_file() -> Optional[str]:
#     possible_paths = [
#         "/etc/secrets/cookies.txt",
#         "/opt/render/project/src/cookies.txt",
#         "cookies.txt",
#     ]
#     for path in possible_paths:
#         if os.path.exists(path):
#             return path
#     return None


# def get_js_runtime() -> Optional[str]:
#     if shutil.which("deno"):
#         return "deno"
#     if shutil.which("node"):
#         return "node"
#     return None


# def download_and_upload(url: str) -> dict:
#     if not all([
#         os.getenv("CLOUDINARY_CLOUD_NAME"),
#         os.getenv("CLOUDINARY_API_KEY"),
#         os.getenv("CLOUDINARY_API_SECRET"),
#     ]):
#         raise RuntimeError("Cloudinary credentials are not set in Render Environment Variables.")

#     temp_dir = tempfile.mkdtemp(prefix="short_")

#     try:
#         ydl_opts = {
#             # सबसे लचीला फॉर्मेट: उपलब्ध बेस्ट वीडियो+ऑडियो को MP4 में मर्ज करेगा
#             "format": "bv*+ba/b",
#             "outtmpl": os.path.join(temp_dir, "%(id)s.%(ext)s"),
#             "merge_output_format": "mp4",
#             "noplaylist": True,
#             "restrictfilenames": True,
#             # YouTube क्लाइंट सेटिंग्स ताकि फॉर्मेट ब्लॉक न हों
#             "extractor_args": {
#                 "youtube": {
#                     "player_client": ["android", "web"],
#                 }
#             },
#         }

#         # Render पर मौजूद Node.js या Deno को JS Runtime के रूप में जोड़ें
#         runtime = get_js_runtime()
#         if runtime:
#             ydl_opts["js_runtimes"] = {runtime: {}}

#         # यदि cookies.txt उपलब्ध है, तो उसे temp_dir में कॉपी करके उपयोग करें
#         cookies_path = get_cookies_file()
#         if cookies_path:
#             temp_cookies = os.path.join(temp_dir, "cookies.txt")
#             shutil.copyfile(cookies_path, temp_cookies)
#             ydl_opts["cookiefile"] = temp_cookies

#         with yt_dlp.YoutubeDL(ydl_opts) as ydl:
#             info = ydl.extract_info(url, download=True)

#         files = [
#             f for f in Path(temp_dir).iterdir()
#             if f.is_file()
#             and f.name != "cookies.txt"
#             and not f.name.endswith((".part", ".ytdl"))
#         ]
#         if not files:
#             raise RuntimeError("Downloaded video file not found.")

#         video_path = str(files[0])

#         upload_result = cloudinary.uploader.upload_large(
#             video_path,
#             resource_type="video",
#             folder="youtube_shorts",
#             chunk_size=6_000_000,
#         )

#         return {
#             "success": True,
#             "title": info.get("title"),
#             "video_id": info.get("id"),
#             "video_url": upload_result["secure_url"],
#             "public_id": upload_result["public_id"],
#             "duration": upload_result.get("duration"),
#         }

#     finally:
#         shutil.rmtree(temp_dir, ignore_errors=True)


# @app.get("/")
# def home():
#     return {
#         "status": "running",
#         "message": "Shorts to Cloudinary API is live!",
#         "ffmpeg_installed": shutil.which("ffmpeg") is not None,
#         "js_runtime": get_js_runtime(),
#         "cookies_loaded": get_cookies_file() is not None,
#     }


# @app.get("/download")
# async def download_short(url: str = Query(..., description="YouTube Shorts URL")):
#     try:
#         result = await run_in_threadpool(download_and_upload, url)
#         return result
#     except Exception as e:
#         raise HTTPException(status_code=500, detail=str(e))
###########################


import os
import re
import shutil
import tempfile
import logging
import asyncio
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import cloudinary
import cloudinary.uploader
import yt_dlp

from fastapi import FastAPI, HTTPException, Header, Query
from starlette.concurrency import run_in_threadpool


# --------------------------------------------------
# LOGGING
# --------------------------------------------------

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("shorts-api")


# --------------------------------------------------
# ENVIRONMENT VARIABLES
# --------------------------------------------------

def get_positive_int(name: str, default: int) -> int:
    value = os.getenv(name, str(default))

    try:
        number = int(value)
    except ValueError:
        raise RuntimeError(
            f"Invalid Render environment variable: {name}. "
            f"Expected a positive integer."
        )

    if number < 1:
        raise RuntimeError(
            f"Invalid Render environment variable: {name}. "
            f"Value must be greater than zero."
        )

    return number


CLOUDINARY_CLOUD_NAME = os.getenv("CLOUDINARY_CLOUD_NAME")
CLOUDINARY_API_KEY = os.getenv("CLOUDINARY_API_KEY")
CLOUDINARY_API_SECRET = os.getenv("CLOUDINARY_API_SECRET")

API_KEY = os.getenv("API_KEY")

MAX_CONCURRENT_DOWNLOADS = get_positive_int(
    "MAX_CONCURRENT_DOWNLOADS", 1
)

MAX_VIDEO_DURATION_SECONDS = get_positive_int(
    "MAX_VIDEO_DURATION_SECONDS", 180
)

MAX_FILE_SIZE_MB = get_positive_int(
    "MAX_FILE_SIZE_MB", 200
)

MAX_FILE_SIZE_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024


# --------------------------------------------------
# FASTAPI APPLICATION
# --------------------------------------------------

app = FastAPI(
    title="YouTube Shorts to Cloudinary API",
    description="Processes authorized video URLs and uploads videos to Cloudinary.",
    version="2.0.0",
)


# Limits simultaneous downloads within this application process.
download_semaphore = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)


# --------------------------------------------------
# CLOUDINARY CONFIGURATION
# --------------------------------------------------

def configure_cloudinary():
    if not all([
        CLOUDINARY_CLOUD_NAME,
        CLOUDINARY_API_KEY,
        CLOUDINARY_API_SECRET,
    ]):
        raise RuntimeError(
            "Cloudinary credentials are missing. "
            "Configure CLOUDINARY_CLOUD_NAME, "
            "CLOUDINARY_API_KEY and CLOUDINARY_API_SECRET "
            "in Render Environment Variables."
        )

    cloudinary.config(
        cloud_name=CLOUDINARY_CLOUD_NAME,
        api_key=CLOUDINARY_API_KEY,
        api_secret=CLOUDINARY_API_SECRET,
        secure=True,
    )


# --------------------------------------------------
# API KEY VALIDATION
# --------------------------------------------------

def verify_api_key(provided_key: str | None):
    if not API_KEY:
        raise HTTPException(
            status_code=503,
            detail="API_KEY is not configured on the server.",
        )

    if not provided_key:
        raise HTTPException(
            status_code=401,
            detail="Missing API key.",
        )

    import hmac

    if not hmac.compare_digest(provided_key, API_KEY):
        raise HTTPException(
            status_code=403,
            detail="Invalid API key.",
        )


# --------------------------------------------------
# YOUTUBE URL VALIDATION
# --------------------------------------------------

VIDEO_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{11}$")

ALLOWED_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "youtu.be",
    "www.youtu.be",
}


def validate_youtube_url(url: str) -> str:
    """
    Validate a YouTube URL and return its video ID.
    Supports Shorts URLs, standard watch URLs and youtu.be URLs.
    """

    try:
        parsed = urlparse(url.strip())
    except Exception:
        raise ValueError("Invalid video URL.")

    if parsed.scheme not in ("http", "https"):
        raise ValueError("URL must start with http:// or https://.")

    hostname = (parsed.hostname or "").lower()

    if hostname not in ALLOWED_YOUTUBE_HOSTS:
        raise ValueError("Only supported YouTube URLs are accepted.")

    video_id = None

    if hostname in {"youtu.be", "www.youtu.be"}:
        video_id = parsed.path.strip("/").split("/")[0]

    elif parsed.path.startswith("/shorts/"):
        parts = parsed.path.strip("/").split("/")
        if len(parts) == 2:
            video_id = parts[1]

    elif parsed.path == "/watch":
        video_id = parse_qs(parsed.query).get("v", [None])[0]

    if not video_id or not VIDEO_ID_PATTERN.fullmatch(video_id):
        raise ValueError("Could not identify a valid YouTube video ID.")

    return video_id


# --------------------------------------------------
# VIDEO DURATION VALIDATION
# --------------------------------------------------

def check_video_duration(info: dict, incomplete: bool = False):
    """
    yt-dlp match_filter:
    Return a message to reject a video, or None to allow it.
    """

    duration = info.get("duration")

    if duration is None:
        return "Video duration could not be determined."

    if duration > MAX_VIDEO_DURATION_SECONDS:
        return (
            f"Video exceeds the maximum allowed duration "
            f"of {MAX_VIDEO_DURATION_SECONDS} seconds."
        )

    return None


# --------------------------------------------------
# FIND DOWNLOADED VIDEO
# --------------------------------------------------

SUPPORTED_VIDEO_EXTENSIONS = {
    ".mp4",
    ".mkv",
    ".webm",
    ".mov",
    ".m4v",
}


def find_downloaded_video(temp_dir: str, video_id: str) -> Path:
    directory = Path(temp_dir)

    candidates = [
        file_path
        for file_path in directory.iterdir()
        if file_path.is_file()
        and file_path.suffix.lower() in SUPPORTED_VIDEO_EXTENSIONS
        and file_path.name.startswith(video_id)
    ]

    if not candidates:
        raise RuntimeError("Downloaded video file was not found.")

    # Prefer the largest completed video file.
    candidates.sort(
        key=lambda file_path: file_path.stat().st_size,
        reverse=True,
    )

    return candidates[0]


# --------------------------------------------------
# DOWNLOAD AND UPLOAD PROCESS
# --------------------------------------------------

def download_and_upload(url: str, video_id: str) -> dict:
    configure_cloudinary()

    temp_dir = tempfile.mkdtemp(prefix="shorts_")

    try:
        output_template = os.path.join(
            temp_dir,
            "%(id)s.%(ext)s",
        )

        ydl_opts = {
            "format": "bv*+ba/b",
            "outtmpl": output_template,
            "merge_output_format": "mp4",
            "noplaylist": True,
            "restrictfilenames": True,
            "socket_timeout": 30,
            "retries": 1,
            "fragment_retries": 1,
            "extractor_retries": 1,
            "max_filesize": MAX_FILE_SIZE_BYTES,
            "match_filter": check_video_duration,
            "quiet": True,
            "no_warnings": True,
        }

        logger.info("Starting video processing for ID: %s", video_id)

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)

        if not info:
            raise RuntimeError("Could not retrieve video information.")

        downloaded_file = find_downloaded_video(
            temp_dir,
            video_id,
        )

        actual_file_size = downloaded_file.stat().st_size

        if actual_file_size > MAX_FILE_SIZE_BYTES:
            raise RuntimeError(
                f"Video exceeds the maximum file size of "
                f"{MAX_FILE_SIZE_MB} MB."
            )

        if actual_file_size == 0:
            raise RuntimeError("Downloaded video file is empty.")

        logger.info(
            "Download completed. Uploading video ID: %s",
            video_id,
        )

        upload_result = cloudinary.uploader.upload_large(
            str(downloaded_file),
            resource_type="video",
            folder="youtube_shorts",
            chunk_size=6_000_000,
        )

        return {
            "success": True,
            "message": "Video processed and uploaded successfully.",
            "title": info.get("title"),
            "video_id": info.get("id"),
            "video_url": upload_result.get("secure_url"),
            "public_id": upload_result.get("public_id"),
            "duration": info.get("duration"),
            "file_size_bytes": actual_file_size,
            "file_size_mb": round(
                actual_file_size / (1024 * 1024), 2
            ),
        }

    finally:
        # Always remove temporary files, including after an error.
        shutil.rmtree(temp_dir, ignore_errors=True)


# --------------------------------------------------
# HEALTH CHECK
# --------------------------------------------------

@app.get("/")
async def home():
    return {
        "status": "running",
        "service": "YouTube Shorts to Cloudinary API",
        "version": "2.0.0",
        "ffmpeg_installed": shutil.which("ffmpeg") is not None,
        "api_key_configured": bool(API_KEY),
        "cloudinary_configured": all([
            CLOUDINARY_CLOUD_NAME,
            CLOUDINARY_API_KEY,
            CLOUDINARY_API_SECRET,
        ]),
        "max_concurrent_downloads": MAX_CONCURRENT_DOWNLOADS,
        "max_video_duration_seconds": MAX_VIDEO_DURATION_SECONDS,
        "max_file_size_mb": MAX_FILE_SIZE_MB,
    }


# --------------------------------------------------
# DOWNLOAD ENDPOINT
# --------------------------------------------------

@app.get("/download")
async def download_short(
    url: str = Query(
        ...,
        description="Supported YouTube Shorts or video URL",
    ),
    x_api_key: str | None = Header(
        default=None,
        alias="X-API-Key",
    ),
):
    verify_api_key(x_api_key)

    try:
        video_id = validate_youtube_url(url)
    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        )

    # Do not wait indefinitely when all download slots are occupied.
    if download_semaphore.locked():
        raise HTTPException(
            status_code=429,
            detail="The service is busy. Please try again later.",
        )

    acquired = False

    try:
        await download_semaphore.acquire()
        acquired = True

        result = await run_in_threadpool(
            download_and_upload,
            url,
            video_id,
        )

        return result

    except yt_dlp.utils.DownloadError:
        logger.exception(
            "Video source rejected or download failed for ID: %s",
            video_id,
        )

        raise HTTPException(
            status_code=503,
            detail=(
                "The video source could not be accessed. "
                "It may require sign-in, be unavailable, or restrict downloads. "
                "Use an authorized source or provide an authorized video file."
            ),
        )

    except RuntimeError as error:
        logger.warning("Video processing error: %s", error)

        raise HTTPException(
            status_code=400,
            detail=str(error),
        )

    except Exception:
        logger.exception(
            "Unexpected processing error for video ID: %s",
            video_id,
        )

        raise HTTPException(
            status_code=500,
            detail="An unexpected error occurred while processing the video.",
        )

    finally:
        if acquired:
            download_semaphore.release()
