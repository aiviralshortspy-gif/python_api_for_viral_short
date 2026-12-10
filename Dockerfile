# Stage 1: Official bgutil PO Token server image से सर्वर और Node.js प्राप्त करें
FROM brainicism/bgutil-ytdlp-pot-provider:latest AS pot-provider

# Stage 2: Main FastAPI + yt-dlp application
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DENO_INSTALL="/root/.deno" \
    PATH="/root/.deno/bin:${PATH}"

# System dependencies (ffmpeg, curl, unzip) और Deno (/install.sh के साथ) इंस्टॉल करें
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    unzip \
    ca-certificates \
    && curl -fsSL https://deno.land | sh \
    && apt-get purge -y --auto-remove curl unzip \
    && rm -rf /var/lib/apt/lists/*

# Stage 1 से Node.js बाइनरी और bgutil server कोड कॉपी करें
COPY --from=pot-provider /usr/local/bin/node /usr/local/bin/node
COPY --from=pot-provider /app /opt/bgutil-pot

WORKDIR /app

# Python dependencies इंस्टॉल करें
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Application code कॉपी करें
COPY . .

# पहले बैकग्राउंड में PO Token सर्वर (port 4416) शुरू करें, फिर FastAPI (Uvicorn) चलाएं
CMD ["sh", "-c", "node /opt/bgutil-pot/build/main.js --port 4416 & uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}"]
