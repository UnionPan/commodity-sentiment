#!/usr/bin/env bash
# deploy/smoke.sh — Execute the job once and verify output landed in BigQuery.

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=env.sh
source "${SCRIPT_DIR}/env.sh"

echo "=============================================="
echo " Smoke test: ${JOB_NAME}"
echo "=============================================="

info "Executing job (blocks until finish, can take 2-5 min on first run)..."
gcloud run jobs execute "${JOB_NAME}" \
  --region="${REGION}" \
  --wait

ok "Job finished. Pulling recent BQ rows..."

bq --project_id="${PROJECT_ID}" query --use_legacy_sql=false --format=prettyjson \
"SELECT commodity, sentiment_label, sentiment_score, composite_score, scored_at
   FROM \`${PROJECT_ID}.${BQ_DATASET}.${BQ_TABLE_SCORES}\`
  ORDER BY scored_at DESC
  LIMIT 20" || warn "No rows yet — check logs above."

echo
ok "Smoke test done. Review the output above."
