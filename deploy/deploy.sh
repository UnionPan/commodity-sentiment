#!/usr/bin/env bash
# deploy/deploy.sh — Build → push → deploy → schedule.
#
# Steps:
#   1. Submit Docker build to Cloud Build (no local docker daemon needed)
#   2. Create/update the Cloud Run Job with the new image
#   3. Create/update the Cloud Scheduler entry to trigger it weekly
#
# Usage:
#   ./deploy/deploy.sh              # full build + deploy + schedule
#   SKIP_BUILD=1 ./deploy/deploy.sh # reuse the latest image in Artifact Registry
#   SKIP_SCHEDULER=1 ./deploy/deploy.sh

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
# shellcheck source=env.sh
source "${SCRIPT_DIR}/env.sh"

echo "=============================================="
echo " Deploy ${JOB_NAME} → ${PROJECT_ID}/${REGION}"
echo "=============================================="

gcloud config set project "${PROJECT_ID}" >/dev/null

# ----------------------------------------------------------------------------
# 1. BUILD + PUSH the image via Cloud Build
# ----------------------------------------------------------------------------
if [[ "${SKIP_BUILD:-0}" == "1" ]]; then
  # Use the most recently pushed image tag.
  LATEST_DIGEST="$(gcloud artifacts docker images list \
      "${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/${IMAGE_NAME}" \
      --sort-by=~UPDATE_TIME --limit=1 --format='value(version)' 2>/dev/null)"
  if [[ -z "${LATEST_DIGEST}" ]]; then
    err "SKIP_BUILD=1 but no existing image found. Run without SKIP_BUILD first."
    exit 1
  fi
  IMAGE_URI="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/${IMAGE_NAME}@${LATEST_DIGEST}"
  warn "Skipping build. Reusing: ${IMAGE_URI}"
else
  info "Submitting Cloud Build (this is where the ~500MB torch image is built)..."
  info "Image: ${IMAGE_URI}"
  # --machine-type=e2-highcpu-8 shortens the FinBERT download step.
  gcloud builds submit "${REPO_ROOT}" \
    --tag="${IMAGE_URI}" \
    --machine-type=e2-highcpu-8 \
    --timeout=1800s
  ok "Image pushed: ${IMAGE_URI}"
fi

# ----------------------------------------------------------------------------
# 2. DEPLOY the Cloud Run Job (create or update)
# ----------------------------------------------------------------------------
# Env vars that runner.py reads at startup.
ENV_VARS="RUN_MODE=gcp"
ENV_VARS="${ENV_VARS},GCP_PROJECT_ID=${PROJECT_ID}"
ENV_VARS="${ENV_VARS},GCP_REGION=${REGION}"
ENV_VARS="${ENV_VARS},PUBSUB_TOPIC_RAW=${PUBSUB_TOPIC_RAW}"
ENV_VARS="${ENV_VARS},PUBSUB_TOPIC_SENTIMENT=${PUBSUB_TOPIC_SENTIMENT}"
ENV_VARS="${ENV_VARS},BQ_DATASET=${BQ_DATASET}"
ENV_VARS="${ENV_VARS},BQ_TABLE_RAW=${BQ_TABLE_RAW}"
ENV_VARS="${ENV_VARS},BQ_TABLE_SCORES=${BQ_TABLE_SCORES}"
ENV_VARS="${ENV_VARS},GCS_BUCKET=${GCS_BUCKET}"
ENV_VARS="${ENV_VARS},LOG_LEVEL=INFO"

JOB_EXISTS=0
if gcloud run jobs describe "${JOB_NAME}" --region="${REGION}" >/dev/null 2>&1; then
  JOB_EXISTS=1
fi

# Common args used for both create and update.
COMMON_ARGS=(
  --region="${REGION}"
  --image="${IMAGE_URI}"
  --service-account="${SA_EMAIL}"
  --cpu="${JOB_CPU}"
  --memory="${JOB_MEMORY}"
  --task-timeout="${JOB_TIMEOUT}"
  --max-retries="${JOB_MAX_RETRIES}"
  --set-env-vars="${ENV_VARS}"
)

if [[ "${JOB_EXISTS}" == "1" ]]; then
  info "Updating existing Cloud Run Job '${JOB_NAME}'..."
  gcloud run jobs update "${JOB_NAME}" "${COMMON_ARGS[@]}"
  ok "Job updated."
else
  info "Creating Cloud Run Job '${JOB_NAME}'..."
  gcloud run jobs create "${JOB_NAME}" "${COMMON_ARGS[@]}"
  ok "Job created."
fi

# ----------------------------------------------------------------------------
# 3. CLOUD SCHEDULER
# ----------------------------------------------------------------------------
# Cloud Scheduler triggers the Cloud Run Job via the Admin API. The scheduler
# authenticates with OAuth using SA_EMAIL (which we just granted run.invoker).
if [[ "${SKIP_SCHEDULER:-0}" == "1" ]]; then
  warn "SKIP_SCHEDULER=1 — not touching the scheduler."
else
  JOB_URI="https://${REGION}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${PROJECT_ID}/jobs/${JOB_NAME}:run"

  SCHED_ARGS=(
    --location="${REGION}"
    --schedule="${SCHEDULER_CRON}"
    --time-zone="${SCHEDULER_TZ}"
    --uri="${JOB_URI}"
    --http-method=POST
    --oauth-service-account-email="${SA_EMAIL}"
    --description="Weekly run of ${JOB_NAME} after CFTC CoT drops"
  )

  if gcloud scheduler jobs describe "${SCHEDULER_NAME}" --location="${REGION}" >/dev/null 2>&1; then
    info "Updating scheduler '${SCHEDULER_NAME}'..."
    gcloud scheduler jobs update http "${SCHEDULER_NAME}" "${SCHED_ARGS[@]}"
  else
    info "Creating scheduler '${SCHEDULER_NAME}'..."
    gcloud scheduler jobs create http "${SCHEDULER_NAME}" "${SCHED_ARGS[@]}"
  fi
  ok "Scheduler configured: ${SCHEDULER_CRON} ${SCHEDULER_TZ}"
fi

echo
echo "=============================================="
ok "Deploy complete."
echo "=============================================="
cat <<EOF

Next steps:
  # Run the job now to smoke-test (takes ~2–5 min):
  gcloud run jobs execute ${JOB_NAME} --region=${REGION} --wait

  # Tail logs from the most recent execution:
  gcloud beta run jobs executions logs read \\
    \$(gcloud run jobs executions list --job=${JOB_NAME} \\
        --region=${REGION} --limit=1 --format='value(metadata.name)') \\
    --region=${REGION}

  # Check BigQuery:
  bq query --use_legacy_sql=false \\
    "SELECT commodity, composite_score, scored_at
       FROM \\\`${PROJECT_ID}.${BQ_DATASET}.${BQ_TABLE_SCORES}\\\`
       ORDER BY scored_at DESC LIMIT 20"
EOF
