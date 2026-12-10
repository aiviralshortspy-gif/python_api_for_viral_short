import os
import re
import hmac
import shutil
import tempfile
import logging
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import cloudinary
import cloudinary.uploader
import yt_dlp
from fastapi import FastAPI, HTTPException, Header, Depends
from pydantic import BaseModel, HttpUrl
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
            f"Invalid Render environment variable: {name}. Expected a positive integer."
        )
    if number < 1:
        raise RuntimeError(
            f"Invalid Render environment variable: {name}. Value must be greater than zero."
        )
    return number


CLOUDINARY_CLOUD_NAME = os.getenv("CLOUDINARY_CLOUD_NAME")
CLOUDINARY_API_KEY = os.getenv("CLOUDINARY_API_KEY")
CLOUDINARY_API_SECRET = os.getenv("CLOUDINARY_API_SECRET")
API_KEY = os.getenv("API_KEY")

MAX_CONCURRENT_DOWNLOADS = get_positive_int("MAX_CONCURRENT_DOWNLOADS", 1)
MAX_VIDEO_DURATION_SECONDS = get_positive_int("MAX_VIDEO_DURATION_SECONDS", 180)
MAX_FILE_SIZE_MB = get_positive_int("MAX_FILE_SIZE_MB", 200)
MAX_FILE_SIZE_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024

# Optional Render Secret File path for YouTube cookies
RENDER_COOKIES_PATH = Path("/etc/secrets/cookies.txt")

download_semaphore = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)


# --------------------------------------------------
# LIFESPAN & CLOUDINARY CONFIGURATION
# --------------------------------------------------
def configure_cloudinary():
    if not all([CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, CLOUDINARY_API_SECRET]):
        raise RuntimeError(
            "Cloudinary credentials are missing. Configure CLOUDINARY_CLOUD_NAME, "
            "CLOUDINARY_API_KEY, and CLOUDINARY_API_SECRET in Render Environment Variables."
        )
    cloudinary.config(
        cloud_name=CLOUDINARY_CLOUD_NAME,
        api_key=CLOUDINARY_API_KEY,
        api_secret=CLOUDINARY_API_SECRET,
        secure=True,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_cloudinary()
    logger.info("Cloudinary configured successfully.")
    yield


# --------------------------------------------------
# FASTAPI APPLICATION & SCHEMAS
# --------------------------------------------------
app = FastAPI(
    title="YouTube Shorts to Cloudinary API",
    description="Processes authorized YouTube Shorts URLs and uploads videos to Cloudinary.",
    version="2.1.0",
    lifespan=lifespan,
)


class DownloadRequest(BaseModel):
    url: HttpUrl


# --------------------------------------------------
# API KEY VALIDATION DEPENDENCY
# --------------------------------------------------
def verify_api_key(x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    if not API_KEY:
        raise HTTPException(
            status_code=503,
            detail="API_KEY is not configured on the server.",
        )
    if not x_api_key:
        raise HTTPException(
            status_code=401,
            detail="Missing X-API-Key header.",
        )
    if not hmac.compare_digest(x_api_key, API_KEY):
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
    "https://youtube.com",
    "https://youtube.com",
    "youtu.be",
    "www.youtu.be",
}


def validate_youtube_url(url: str) -> str:
    parsed = urlparse(url.strip())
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
SUPPORTED_VIDEO_EXTENSIONS = {".mp4", ".mkv", ".webm", ".mov", ".m4v"}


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

    candidates.sort(key=lambda file_path: file_path.stat().st_size, reverse=True)
    return candidates[0]


# --------------------------------------------------
# DOWNLOAD AND UPLOAD PROCESS
# --------------------------------------------------
def download_and_upload(url: str, video_id: str) -> dict:
    temp_dir = tempfile.mkdtemp(prefix="shorts_")
    try:
        output_template = os.path.join(temp_dir, "%(id)s.%(ext)s")

        ydl_opts = {
            "format": "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
            "outtmpl": output_template,
            "merge_output_format": "mp4",
            "noplaylist": True,
            "restrictfilenames": True,
            "socket_timeout": 30,
            "retries": 2,
            "fragment_retries": 2,
            "extractor_retries": 2,
            "max_filesize": MAX_FILE_SIZE_BYTES,
            "match_filter": check_video_duration,
            "quiet": True,
            "no_warnings": True,
        }

        # Copy read-only Render Secret File to writable temp_dir if present
        if RENDER_COOKIES_PATH.is_file():
            temp_cookies = os.path.join(temp_dir, "cookies.txt")
            shutil.copy2(RENDER_COOKIES_PATH, temp_cookies)
            ydl_opts["cookiefile"] = temp_cookies

        logger.info("Starting video processing for ID: %s", video_id)
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if not info:
                raise RuntimeError("Could not retrieve video information.")

        downloaded_file = find_downloaded_video(temp_dir, video_id)
        actual_file_size = downloaded_file.stat().st_size

        if actual_file_size > MAX_FILE_SIZE_BYTES:
            raise RuntimeError(
                f"Video exceeds the maximum file size of {MAX_FILE_SIZE_MB} MB."
            )
        if actual_file_size == 0:
            raise RuntimeError("Downloaded video file is empty.")

        logger.info("Download completed. Uploading video ID: %s", video_id)
        upload_result = cloudinary.uploader.upload_large(
            str(downloaded_file),
            resource_type="video",
            folder="youtube_shorts",
            public_id=video_id,
            overwrite=False,
            unique_filename=False,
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
            "file_size_mb": round(actual_file_size / (1024 * 1024), 2),
        }
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


# --------------------------------------------------
# ENDPOINTS
# --------------------------------------------------
@app.get("/")
async def home():
    return {
        "status": "running",
        "service": "YouTube Shorts to Cloudinary API",
        "version": "2.1.0",
        "ffmpeg_installed": shutil.which("ffmpeg") is not None,
        "deno_installed": shutil.which("deno") is not None,
        "cookies_configured": RENDER_COOKIES_PATH.is_file(),
        "api_key_configured": bool(API_KEY),
        "cloudinary_configured": all(
            [CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, CLOUDINARY_API_SECRET]
        ),
        "max_concurrent_downloads": MAX_CONCURRENT_DOWNLOADS,
        "max_video_duration_seconds": MAX_VIDEO_DURATION_SECONDS,
        "max_file_size_mb": MAX_FILE_SIZE_MB,
    }


@app.post("/download", dependencies=[Depends(verify_api_key)])
async def download_short(payload: DownloadRequest):
    url_str = str(payload.url)
    try:
        video_id = validate_youtube_url(url_str)
