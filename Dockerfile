FROM python:3.12-slim

WORKDIR /app

# Install FFmpeg, curl, and unzip (needed for Deno installation)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    unzip \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install Deno (JS Runtime for yt-dlp)
RUN curl -fsSL https://deno.land | sh
ENV DENO_INSTALL="/root/.deno"
ENV PATH="${DENO_INSTALL}/bin:${PATH}"

# Install Python packages
COPY requirements.txt .
RUN pip install --no-cache-dir -U -r requirements.txt

# Copy application
COPY main.py .

# Render provides PORT automatically
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-10000}"]
