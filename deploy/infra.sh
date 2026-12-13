#!/usr/bin/env bash
# deploy/infra.sh — Idempotent setup of GCP resources the pipeline needs.
#
# Creates (no-ops if they already exist):
#   1. Artifact Registry repo (Docker)
#   2. GCS bucket for raw archive
#   3. Pub/Sub topics
#   4. BigQuery dataset (tables auto-created by pipeline/bigquery_writer.py)
#   5. IAM bindings the SA needs for Cloud Run Job execution
#
# Safe to re-run.

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=env.sh
source "${SCRIPT_DIR}/env.sh"

echo "=============================================="
echo " Infra setup for ${PROJECT_ID}"
echo "=============================================="

gcloud config set project "${PROJECT_ID}" >/dev/null

# --- 1. Artifact Registry ----------------------------------------------------
if gcloud artifacts repositories describe "${AR_REPO}" \
     --location="${REGION}" >/dev/null 2>&1; then
  ok "Artifact Registry repo exists: ${AR_REPO}"
else
  info "Creating Artifact Registry repo ${AR_REPO}..."
  gcloud artifacts repositories create "${AR_REPO}" \
    --repository-format=docker \
    --location="${REGION}" \
    --description="Commodity sentiment pipeline images"
  ok "Created ${AR_REPO}"
fi

# Configure docker auth for the region (idempotent).
gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet >/dev/null
ok "Docker auth configured for ${REGION}-docker.pkg.dev"

# --- 2. GCS bucket -----------------------------------------------------------
if gcloud storage buckets describe "gs://${GCS_BUCKET}" >/dev/null 2>&1; then
  ok "Bucket exists: gs://${GCS_BUCKET}"
else
  info "Creating bucket gs://${GCS_BUCKET}..."
  gcloud storage buckets create "gs://${GCS_BUCKET}" \
    --location="${REGION}" \
    --uniform-bucket-level-access
  ok "Created gs://${GCS_BUCKET}"
fi

# --- 3. Pub/Sub topics -------------------------------------------------------
for t in "${PUBSUB_TOPIC_RAW}" "${PUBSUB_TOPIC_SENTIMENT}"; do
  if gcloud pubsub topics describe "${t}" >/dev/null 2>&1; then
    ok "Pub/Sub topic exists: ${t}"
  else
    info "Creating topic ${t}..."
    gcloud pubsub topics create "${t}"
    ok "Created ${t}"
  fi
done

# --- 4. BigQuery dataset -----------------------------------------------------
if bq --project_id="${PROJECT_ID}" show --dataset "${PROJECT_ID}:${BQ_DATASET}" >/dev/null 2>&1; then
  ok "BQ dataset exists: ${BQ_DATASET}"
else
  info "Creating BQ dataset ${BQ_DATASET} in ${REGION}..."
  bq --project_id="${PROJECT_ID}" mk --dataset \
     --location="${REGION}" \
     --description="Commodity sentiment pipeline output" \
     "${PROJECT_ID}:${BQ_DATASET}"
  ok "Created ${BQ_DATASET}"
fi

# --- 5. IAM for the runtime SA ----------------------------------------------
# These complement the roles you already granted (bigquery.dataEditor,
# pubsub.editor, storage.objectAdmin, secretmanager.secretAccessor).
# bigquery.jobUser is needed to run load/insert jobs (dataEditor only grants
# table-level writes via the tabledata API; insert_rows_json is fine, but
# jobUser removes ambiguity if you later switch to load jobs).
EXTRA_ROLES=(
  roles/bigquery.jobUser
  roles/logging.logWriter
  roles/monitoring.metricWriter
)
echo
info "Ensuring runtime SA has Cloud Run-friendly roles..."
for role in "${EXTRA_ROLES[@]}"; do
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${SA_EMAIL}" \
    --role="${role}" \
    --condition=None \
    --quiet >/dev/null
  ok "  ${role}"
done

# --- 6. Cloud Scheduler needs permission to invoke Cloud Run Jobs -----------
# The default Compute Engine SA invokes scheduled jobs; we'll grant the
# sentiment SA invoker rights so we can also invoke via `gcloud run jobs execute`.
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/run.invoker" \
  --condition=None \
  --quiet >/dev/null
ok "  roles/run.invoker (for SA to invoke the job)"

echo
echo "=============================================="
ok "Infra setup complete."
echo "=============================================="
