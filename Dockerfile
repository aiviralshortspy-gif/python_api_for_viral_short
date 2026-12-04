FROM denoland/deno:bin AS deno_bin
FROM python:3.12-slim

WORKDIR /app

# Install FFmpeg
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Copy Deno binary directly (no curl/sh errors)
COPY --from=deno_bin /deno /usr/local/bin/deno

# Install Python packages
COPY requirements.txt .
RUN pip install --no-cache-dir -U -r requirements.txt

# Copy application
COPY main.py .

# Render provides PORT automatically
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-10000}"]
