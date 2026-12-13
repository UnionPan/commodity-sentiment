#!/usr/bin/env bash
# deploy/preflight.sh — Read-only audit of your GCP project.
#
# Answers: "what's set up, what's missing?" before we create any resources.
# Safe to run any time; creates nothing.

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=env.sh
source "${SCRIPT_DIR}/env.sh"

echo "=============================================="
echo " Preflight audit for ${PROJECT_ID}"
echo "=============================================="

# --- gcloud CLI + auth -------------------------------------------------------
if ! command -v gcloud >/dev/null; then
  err "gcloud CLI not found. Install: https://cloud.google.com/sdk/docs/install"
  exit 1
fi

ACTIVE_ACCT="$(gcloud config get-value account 2>/dev/null || true)"
if [[ -z "${ACTIVE_ACCT}" || "${ACTIVE_ACCT}" == "(unset)" ]]; then
  err "No active gcloud account. Run: gcloud auth login"
  exit 1
fi
ok "Authenticated as: ${ACTIVE_ACCT}"

ACTIVE_PROJECT="$(gcloud config get-value project 2>/dev/null || true)"
if [[ "${ACTIVE_PROJECT}" != "${PROJECT_ID}" ]]; then
  warn "Active project is '${ACTIVE_PROJECT}', expected '${PROJECT_ID}'."
  info "Fix with: gcloud config set project ${PROJECT_ID}"
else
  ok "Active project: ${PROJECT_ID}"
fi

# --- Billing -----------------------------------------------------------------
# The `gcloud billing projects describe` call requires roles/billing.viewer on
# the BILLING ACCOUNT (not just the project), so it commonly fails for users
# who only have project-level permissions. A failure here doesn't mean billing
# is off — it just means we can't confirm it from this account. We distinguish
# the three cases explicitly.
BILLING_OUT="$(gcloud billing projects describe "${PROJECT_ID}" \
               --format='value(billingEnabled)' 2>&1 || true)"
if [[ "${BILLING_OUT}" == "True" || "${BILLING_OUT}" == "true" ]]; then
  ok "Billing enabled"
elif [[ "${BILLING_OUT}" == "False" || "${BILLING_OUT}" == "false" ]]; then
  err "Billing NOT enabled on ${PROJECT_ID}"
elif grep -qiE 'permission|denied|forbidden' <<<"${BILLING_OUT}"; then
  warn "Can't verify billing (no billing-account viewer role on this account)."
  info "If deploys succeed, billing is on. To silence this: grant your user"
  info "roles/billing.viewer on the billing account, or ignore."
else
  warn "Billing state unknown: ${BILLING_OUT}"
fi

# --- APIs --------------------------------------------------------------------
echo
echo "— Enabled APIs —"
REQUIRED_APIS=(
  run.googleapis.com
  cloudbuild.googleapis.com
  artifactregistry.googleapis.com
  cloudscheduler.googleapis.com
  pubsub.googleapis.com
  bigquery.googleapis.com
  storage.googleapis.com
  iam.googleapis.com
)
ENABLED="$(gcloud services list --enabled --format='value(config.name)' 2>/dev/null)"
for api in "${REQUIRED_APIS[@]}"; do
  if grep -qx "${api}" <<<"${ENABLED}"; then
    ok "${api}"
  else
    err "${api} NOT enabled"
  fi
done

# --- Service account ---------------------------------------------------------
echo
echo "— Service account —"
if gcloud iam service-accounts describe "${SA_EMAIL}" >/dev/null 2>&1; then
  ok "SA exists: ${SA_EMAIL}"
  echo "  Roles:"
  gcloud projects get-iam-policy "${PROJECT_ID}" \
    --flatten="bindings[].members" \
    --filter="bindings.members:serviceAccount:${SA_EMAIL}" \
    --format="value(bindings.role)" | sort -u | sed 's/^/    • /'
else
  err "SA not found: ${SA_EMAIL}"
fi

# --- Artifact Registry -------------------------------------------------------
echo
echo "— Artifact Registry —"
if gcloud artifacts repositories describe "${AR_REPO}" \
     --location="${REGION}" >/dev/null 2>&1; then
  ok "Repo '${AR_REPO}' exists in ${REGION}"
else
  warn "Repo '${AR_REPO}' not found (will be created by infra.sh)"
fi

# --- GCS bucket --------------------------------------------------------------
echo
echo "— GCS —"
if gcloud storage buckets describe "gs://${GCS_BUCKET}" >/dev/null 2>&1; then
  ok "Bucket gs://${GCS_BUCKET} exists"
else
  warn "Bucket gs://${GCS_BUCKET} not found (will be created)"
fi

# --- Pub/Sub -----------------------------------------------------------------
echo
echo "— Pub/Sub topics —"
for t in "${PUBSUB_TOPIC_RAW}" "${PUBSUB_TOPIC_SENTIMENT}"; do
  if gcloud pubsub topics describe "${t}" >/dev/null 2>&1; then
    ok "${t}"
  else
    warn "${t} not found (will be created)"
  fi
done

# --- BigQuery ----------------------------------------------------------------
echo
echo "— BigQuery —"
if bq --project_id="${PROJECT_ID}" show --dataset "${PROJECT_ID}:${BQ_DATASET}" >/dev/null 2>&1; then
  ok "Dataset ${BQ_DATASET}"
  for tbl in "${BQ_TABLE_RAW}" "${BQ_TABLE_SCORES}"; do
    if bq --project_id="${PROJECT_ID}" show "${PROJECT_ID}:${BQ_DATASET}.${tbl}" >/dev/null 2>&1; then
      ok "  table ${tbl}"
    else
      info "  table ${tbl} missing (auto-created on first run)"
    fi
  done
else
  warn "Dataset ${BQ_DATASET} not found (will be created)"
fi

# --- Cloud Run Job -----------------------------------------------------------
echo
echo "— Cloud Run Job —"
if gcloud run jobs describe "${JOB_NAME}" --region="${REGION}" >/dev/null 2>&1; then
  ok "Job ${JOB_NAME} deployed in ${REGION}"
else
  info "Job ${JOB_NAME} not deployed yet"
fi

# --- Scheduler ---------------------------------------------------------------
echo
echo "— Scheduler —"
if gcloud scheduler jobs describe "${SCHEDULER_NAME}" --location="${REGION}" >/dev/null 2>&1; then
  ok "Scheduler ${SCHEDULER_NAME} exists"
else
  info "Scheduler ${SCHEDULER_NAME} not created yet"
fi

echo
echo "=============================================="
ok "Preflight complete."
echo "=============================================="
