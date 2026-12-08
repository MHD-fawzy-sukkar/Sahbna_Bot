# Production Dockerfile for Railway and other container hosts
FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DENO_V8_FLAGS="--max-old-space-size=144,--max-semi-space-size=4,--optimize-for-size" \
    ENV=production \
    PORT=7860

# Install runtime system dependencies (ffmpeg for audio extraction)
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Install Deno JS runtime required by yt-dlp for YouTube challenge solving
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

# Create a dedicated non-root user (UID 1000 is recommended by Hugging Face Spaces)
RUN groupadd --gid 1000 appuser \
    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/bash appuser

WORKDIR /home/appuser/app

# Install Python dependencies first for optimal build-layer caching
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy application source owned by the non-root user
COPY --chown=appuser:appuser app ./app

USER appuser

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.getenv('PORT', '7860'); urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3)" || exit 1

# Exec form ensures SIGTERM/SIGINT are delivered directly to Python for graceful shutdown
CMD ["python", "-m", "app.main"]
