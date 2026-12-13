"""
config.py — Central configuration for commodity-sentiment pipeline.
Reads from environment variables (populated via .env in local mode).
"""

import os
import logging
from pathlib import Path
from dotenv import load_dotenv

# Load .env if present (local dev only; Cloud Functions use env vars directly)
_env_path = Path(__file__).parent / ".env"
if _env_path.exists():
    load_dotenv(_env_path)

# ── GCP ──────────────────────────────────────────────────────────────────────
GCP_PROJECT_ID: str = os.environ["GCP_PROJECT_ID"]
GCP_REGION: str = os.getenv("GCP_REGION", "us-central1")

# GOOGLE_APPLICATION_CREDENTIALS is picked up automatically by GCP client libs.
# Set it in .env for local dev; on Cloud Functions it is implicit.
_creds = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "")
if _creds:
    os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = os.path.expanduser(_creds)

# ── Pub/Sub ───────────────────────────────────────────────────────────────────
PUBSUB_TOPIC_RAW: str = os.getenv("PUBSUB_TOPIC_RAW", "raw-news-feed")
PUBSUB_TOPIC_SENTIMENT: str = os.getenv("PUBSUB_TOPIC_SENTIMENT", "sentiment-scores")

# ── BigQuery ──────────────────────────────────────────────────────────────────
BQ_DATASET: str = os.getenv("BQ_DATASET", "commodity_sentiment")
BQ_TABLE_RAW: str = os.getenv("BQ_TABLE_RAW", "raw_signals")
BQ_TABLE_SCORES: str = os.getenv("BQ_TABLE_SCORES", "sentiment_scores")

# ── GCS ───────────────────────────────────────────────────────────────────────
GCS_BUCKET: str = os.getenv("GCS_BUCKET", "commodity-sentiment-bot-raw")

# ── Market data ───────────────────────────────────────────────────────────────
CME_API_KEY: str = os.getenv("CME_API_KEY", "")

# ── NLP model ─────────────────────────────────────────────────────────────────
FINBERT_MODEL: str = os.getenv("FINBERT_MODEL", "ProsusAI/finbert")

# ── Runtime ───────────────────────────────────────────────────────────────────
RUN_MODE: str = os.getenv("RUN_MODE", "local")   # "local" | "gcp"

# ── Logging ───────────────────────────────────────────────────────────────────
LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)

def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
