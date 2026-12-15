FROM python:3.11-slim-bookworm

# muse2api（协议版）：纯协议直连 muse.ai，无需 Chromium / CDP / 浏览器扩展
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    MUSE2API_HOME=/app \
    MUSE2API_HOST=0.0.0.0 \
    MUSE2API_PORT=18610

ARG BUILD_SHA=
ENV MUSE2API_BUILD_SHA=$BUILD_SHA
LABEL org.opencontainers.image.revision=$BUILD_SHA

WORKDIR /app

# ffmpeg 用于视频缩略图；tini 负责回收子进程
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    tini \
    ca-certificates \
    curl \
    git \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py ./
COPY admin.html version.json requirements.txt README.md ./
COPY web/ ./web/
COPY deploy/ ./deploy/
COPY extension/ ./extension/
COPY tools/ ./tools/

RUN mkdir -p /app/data/media /app/data/downloads

VOLUME ["/app/data"]

EXPOSE 18610

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "18610"]
