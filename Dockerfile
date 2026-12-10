
# Deno JavaScript runtime
FROM denoland/deno:bin AS deno_bin

# Python base image
FROM python:3.12-slim

WORKDIR /app

# Prevent Python output buffering in Render logs
ENV PYTHONUNBUFFERED=1

# Install FFmpeg and certificates
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Copy Deno runtime
COPY --from=deno_bin /deno /usr/local/bin/deno

# Install Python dependencies
COPY requirements.txt .

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Copy application
COPY main.py .

# Start FastAPI
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-10000}"]
