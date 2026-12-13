# syntax=docker/dockerfile:1.6
#
# Commodity-sentiment pipeline — Cloud Run Job image.
#
# Design notes:
#   - python:3.11-slim keeps the base small; we add build tools only for pip
#     installs that need them and purge them at the end.
#   - torch is installed from the CPU-only index so the image does not pull
#     in CUDA (~2GB saved, and Cloud Run Jobs don't have GPUs anyway).
#   - FinBERT weights are baked into the image during build via a tiny
#     snapshot_download step. This means cold-start time on Cloud Run is
#     dominated by image pull, not by HuggingFace downloads, and we don't
#     need outbound HF network access at runtime.
#   - HF_HOME/TRANSFORMERS_CACHE point at /app/.hf-cache so the cached
#     weights are found at runtime.

FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore \
    HF_HOME=/app/.hf-cache \
    TRANSFORMERS_CACHE=/app/.hf-cache \
    HF_HUB_DISABLE_TELEMETRY=1 \
    TOKENIZERS_PARALLELISM=false

WORKDIR /app

# Minimal system deps. build-essential is only needed transiently for some
# wheels (e.g. older transformers on arm64); we purge it before the final
# layer to keep the image small.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# --- Python deps -------------------------------------------------------------
# Install torch CPU-only FIRST so pip resolves transformers against it.
COPY requirements.txt ./requirements.txt
RUN pip install --index-url https://download.pytorch.org/whl/cpu \
        "torch>=2.2.0" \
 && pip install -r requirements.txt

# --- Pre-download FinBERT ----------------------------------------------------
# Bake weights into the image so runtime has no HF dependency.
ARG FINBERT_MODEL=ProsusAI/finbert
RUN python -c "\
from transformers import AutoTokenizer, AutoModelForSequenceClassification; \
m='${FINBERT_MODEL}'; \
AutoTokenizer.from_pretrained(m); \
AutoModelForSequenceClassification.from_pretrained(m); \
print('FinBERT cached:', m)"

# --- App code ----------------------------------------------------------------
COPY config.py runner.py ./
COPY sources ./sources
COPY models ./models
COPY pipeline ./pipeline

# --- Runtime: force HuggingFace to use the baked-in cache only ---------------
# Weights are already present under /app/.hf-cache (see snapshot step above).
# Without these flags, `from_pretrained` still pings huggingface.co at cold
# start for freshness checks, which triggers 429 "Too Many Requests" warnings
# when many Cloud Run replicas boot at once. Going fully offline is safe
# because the model is pinned into the image at build time.
ENV TRANSFORMERS_OFFLINE=1 \
    HF_HUB_OFFLINE=1

# Cloud Run Jobs run this CMD as the task entrypoint. Override via
# --args in `gcloud run jobs deploy` if you want source-specific tasks.
CMD ["python", "-u", "runner.py", "--source", "all"]
