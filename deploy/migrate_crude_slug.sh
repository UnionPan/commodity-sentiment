#!/usr/bin/env bash
# deploy/migrate_crude_slug.sh
#
# One-shot migration: rename the legacy commodity slug "crude_oil" to
# "crude_oil_wti" in both BigQuery tables, so historical rows align with the
# new slug emitted by the expanded sources/cftc.py and sources/cme.py maps.
#
# Defaults to DRY-RUN: prints how many rows WOULD change, but performs no
# writes. Set APPLY=1 to actually run the UPDATE statements.
#
# Usage:
#   ./deploy/migrate_crude_slug.sh           # dry-run (default)
#   APPLY=1 ./deploy/migrate_crude_slug.sh   # actually run the UPDATE

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=env.sh
source "${SCRIPT_DIR}/env.sh"

OLD_SLUG="${OLD_SLUG:-crude_oil}"
NEW_SLUG="${NEW_SLUG:-crude_oil_wti}"

echo "=============================================="
echo " Migrate '${OLD_SLUG}' → '${NEW_SLUG}'"
echo " Project : ${PROJECT_ID}"
echo " Dataset : ${BQ_DATASET}"
echo "=============================================="

# Run a query, print rows. Wrapper handles --use_legacy_sql=false everywhere.
bq_q() { bq --project_id="${PROJECT_ID}" query --use_legacy_sql=false --format=pretty "$@"; }

# ---------------------------------------------------------------------------
# Preview: how many rows would change in each table?
# ---------------------------------------------------------------------------
for tbl in "${BQ_TABLE_RAW}" "${BQ_TABLE_SCORES}"; do
  fq="\`${PROJECT_ID}.${BQ_DATASET}.${tbl}\`"

  # If the table doesn't exist (e.g. raw_signals never got written to in your
  # current setup), skip it cleanly instead of crashing.
  if ! bq --project_id="${PROJECT_ID}" show "${PROJECT_ID}:${BQ_DATASET}.${tbl}" >/dev/null 2>&1; then
    info "Table ${tbl} does not exist — skipping."
    continue
  fi

  echo
  info "Counting affected rows in ${tbl}..."
  bq_q "
    SELECT
      '${tbl}' AS table_name,
      COUNTIF(commodity = '${OLD_SLUG}')        AS will_rename,
      COUNTIF(commodity = '${NEW_SLUG}')        AS already_new,
      COUNT(*)                                   AS total_rows
    FROM ${fq}
  "
done

# ---------------------------------------------------------------------------
# Apply (only if APPLY=1)
# ---------------------------------------------------------------------------
if [[ "${APPLY:-0}" != "1" ]]; then
  echo
  warn "DRY-RUN only. Re-run with APPLY=1 to perform the UPDATE."
  echo "  APPLY=1 ./deploy/migrate_crude_slug.sh"
  exit 0
fi

echo
echo "Applying UPDATE statements..."

for tbl in "${BQ_TABLE_RAW}" "${BQ_TABLE_SCORES}"; do
  fq="\`${PROJECT_ID}.${BQ_DATASET}.${tbl}\`"

  if ! bq --project_id="${PROJECT_ID}" show "${PROJECT_ID}:${BQ_DATASET}.${tbl}" >/dev/null 2>&1; then
    info "Table ${tbl} does not exist — skipping."
    continue
  fi

  info "Updating ${tbl}..."
  bq_q "
    UPDATE ${fq}
       SET commodity = '${NEW_SLUG}'
     WHERE commodity = '${OLD_SLUG}'
  "
  ok "  done: ${tbl}"
done

echo
ok "Migration complete."
echo
info "Verify with:"
echo "  bq query --use_legacy_sql=false \\"
echo "    \"SELECT commodity, COUNT(*) n FROM \\\`${PROJECT_ID}.${BQ_DATASET}.${BQ_TABLE_SCORES}\\\` GROUP BY commodity ORDER BY n DESC\""
