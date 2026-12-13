# deploy/env.sh — shared variables sourced by all deploy scripts.
# Keep in sync with .env in the project root.

# --- Project / region --------------------------------------------------------
export PROJECT_ID="${PROJECT_ID:-commodity-sentiment-bot}"
export REGION="${REGION:-us-central1}"

# --- Service account (created during your initial gcloud IAM setup) ----------
# Adjust SA_NAME if you named it differently.
export SA_NAME="${SA_NAME:-sentiment-bot}"
export SA_EMAIL="${SA_EMAIL:-${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com}"

# --- Pub/Sub topics ----------------------------------------------------------
export PUBSUB_TOPIC_RAW="${PUBSUB_TOPIC_RAW:-raw-news-feed}"
export PUBSUB_TOPIC_SENTIMENT="${PUBSUB_TOPIC_SENTIMENT:-sentiment-scores}"

# --- BigQuery ----------------------------------------------------------------
export BQ_DATASET="${BQ_DATASET:-commodity_sentiment}"
export BQ_TABLE_RAW="${BQ_TABLE_RAW:-raw_signals}"
export BQ_TABLE_SCORES="${BQ_TABLE_SCORES:-sentiment_scores}"

# --- GCS ---------------------------------------------------------------------
# Bucket names are global; prefix with project to avoid collisions.
export GCS_BUCKET="${GCS_BUCKET:-${PROJECT_ID}-raw}"

# --- Artifact Registry / image ----------------------------------------------
export AR_REPO="${AR_REPO:-commodity-sentiment}"
export IMAGE_NAME="${IMAGE_NAME:-runner}"
export IMAGE_TAG="${IMAGE_TAG:-$(date -u +%Y%m%d-%H%M%S)}"
export IMAGE_URI="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/${IMAGE_NAME}:${IMAGE_TAG}"

# --- Cloud Run Job -----------------------------------------------------------
export JOB_NAME="${JOB_NAME:-commodity-sentiment-runner}"
export JOB_MEMORY="${JOB_MEMORY:-4Gi}"
export JOB_CPU="${JOB_CPU:-2}"
export JOB_TIMEOUT="${JOB_TIMEOUT:-1800s}"   # 30 minutes; FinBERT cold pull + inference
export JOB_MAX_RETRIES="${JOB_MAX_RETRIES:-1}"

# --- Scheduler ---------------------------------------------------------------
# CFTC Commitments of Traders drops every Friday ~3:30pm ET.
# Schedule for 5pm ET Friday to give it ~90 min to publish + retry buffer.
export SCHEDULER_NAME="${SCHEDULER_NAME:-commodity-sentiment-weekly}"
export SCHEDULER_CRON="${SCHEDULER_CRON:-0 17 * * 5}"
export SCHEDULER_TZ="${SCHEDULER_TZ:-America/New_York}"

# --- Colors for pretty output (optional) ------------------------------------
export C_OK=$'\033[0;32m'
export C_WARN=$'\033[0;33m'
export C_ERR=$'\033[0;31m'
export C_DIM=$'\033[0;90m'
export C_RESET=$'\033[0m'

ok()   { echo "${C_OK}✓${C_RESET} $*"; }
warn() { echo "${C_WARN}⚠${C_RESET} $*"; }
err()  { echo "${C_ERR}✗${C_RESET} $*" >&2; }
info() { echo "${C_DIM}—${C_RESET} $*"; }
