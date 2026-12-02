# syntax=docker/dockerfile:1
# ---------- Build stage: install Python dependencies into a venv ----------
FROM python:3.12-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY requirements.txt .
RUN apt-get update && apt-get install -y --no-install-recommends binutils && rm -rf /var/lib/apt/lists/* \
    && pip install -r requirements.txt \
    && pip uninstall -y pip setuptools wheel >/dev/null 2>&1 || true \
    && find /opt/venv -name "*.so" -exec strip --strip-unneeded {} + \
    && find /opt/venv -type d \( -name "__pycache__" -o -name "tests" \) -prune -exec rm -rf {} + \
    && find /opt/venv -name "*.pyi" -delete

# ---------- Runtime stage ----------
FROM python:3.12-slim
ARG VERSION=dev
# Set WITH_OCR=true to bundle Tesseract OCR (+~100 MB). By default images are read by a vision model.
ARG WITH_OCR=false
LABEL org.opencontainers.image.source="https://github.com/jayvenco/docrag" \
      org.opencontainers.image.title="DocRag" \
      org.opencontainers.image.description="Self-hosted document analysis and RAG chat (Qdrant + Ollama/OpenAI/Claude)" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${VERSION}"

# antiword: legacy .doc · tzdata: TZ support · tesseract: optional offline OCR
RUN apt-get update \
    && apt-get install -y --no-install-recommends antiword tzdata \
    && if [ "$WITH_OCR" = "true" ]; then apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng; fi \
    && rm -rf /var/lib/apt/lists/* /usr/share/doc/* /usr/share/man/*

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATA_DIR=/app/data \
    PUID=99 \
    PGID=100 \
    TZ=Etc/UTC \
    OMP_THREAD_LIMIT=1

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY app ./app
COPY CHANGELOG.md ./app/CHANGELOG.md
COPY scripts/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh && mkdir -p /app/data

VOLUME ["/app/data"]
EXPOSE 8000
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=4).status == 200 else 1)"

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
