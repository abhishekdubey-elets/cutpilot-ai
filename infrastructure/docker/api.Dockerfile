# CutPilot AI — API and worker image (shared; the command decides the role)
FROM python:3.12-slim-bookworm AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# ffmpeg/ffprobe for media processing; libgl for OpenCV; fonts for caption burn-in
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg libgl1 libglib2.0-0 fonts-dejavu-core fonts-inter curl redis-server \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY apps/api/pyproject.toml /app/pyproject.toml
COPY apps/api/cutpilot/__init__.py /app/cutpilot/__init__.py
RUN pip install --upgrade pip && pip install -e ".[dev,local-transcription]"

# Background-removal model (ISNet/DIS, Apache-2.0) for thumbnail cut-outs, verified by SHA-256.
RUN mkdir -p /opt/cutpilot-models \
    && curl -fsSL -o /opt/cutpilot-models/isnet-general-use.onnx https://github.com/danielgatis/rembg/releases/download/v0.0.0/isnet-general-use.onnx \
    && echo "60920e99c45464f2ba57bee2ad08c919a52bbf852739e96947fbb4358c0d964a  /opt/cutpilot-models/isnet-general-use.onnx" | sha256sum -c -

COPY apps/api /app

RUN mkdir -p /data/storage /data/work && chmod +x /app/scripts/*.sh

EXPOSE 8000
CMD ["/app/scripts/start-api.sh"]
