# Stage 1: Official bgutil PO Token server image से सर्वर और Node.js प्राप्त करें
FROM brainicism/bgutil-ytdlp-pot-provider:latest AS pot-provider

# Stage 2: Official Deno image से सीधे Deno बाइनरी प्राप्त करें
FROM denoland/deno:bin AS deno-bin

# Stage 3: Main FastAPI + yt-dlp application
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# केवल ffmpeg और ca-certificates इंस्टॉल करें
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Deno, Node.js और bgutil server कोड को सीधे /usr/local/bin और /opt में कॉपी करें
COPY --from=deno-bin /deno /usr/local/bin/deno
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
