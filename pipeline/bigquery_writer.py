"""
pipeline/bigquery_writer.py — BigQuery writer with local dry-run fallback.

Handles two tables:
  1. raw_signals   — raw ingested data (text, positioning, price) as JSON
  2. sentiment_scores — scored signals with FinBERT output + aggregated index

Schema is defined here and auto-created if the table does not exist (useful
on first run). In local mode, rows are written to a local JSONL file instead.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config
from config import get_logger

log = get_logger("bigquery_writer")

# ── Schemas ───────────────────────────────────────────────────────────────────

RAW_SIGNALS_SCHEMA = [
    {"name": "source",       "type": "STRING",    "mode": "REQUIRED"},
    {"name": "commodity",    "type": "STRING",    "mode": "REQUIRED"},
    {"name": "timestamp",    "type": "TIMESTAMP", "mode": "REQUIRED"},
    {"name": "signal_type",  "type": "STRING",    "mode": "NULLABLE"},
    {"name": "payload",      "type": "JSON",      "mode": "NULLABLE"},
    {"name": "tags",         "type": "STRING",    "mode": "REPEATED"},
    {"name": "ingested_at",  "type": "TIMESTAMP", "mode": "NULLABLE"},
]

SENTIMENT_SCORES_SCHEMA = [
    {"name": "source",           "type": "STRING",    "mode": "REQUIRED"},
    {"name": "commodity",        "type": "STRING",    "mode": "REQUIRED"},
    {"name": "timestamp",        "type": "TIMESTAMP", "mode": "REQUIRED"},
    {"name": "signal_type",      "type": "STRING",    "mode": "NULLABLE"},
    {"name": "text",             "type": "STRING",    "mode": "NULLABLE"},
    {"name": "sentiment_label",  "type": "STRING",    "mode": "NULLABLE"},
    {"name": "sentiment_score",  "type": "FLOAT64",   "mode": "NULLABLE"},
    {"name": "positioning_net",  "type": "INT64",     "mode": "NULLABLE"},
    {"name": "price_momentum",   "type": "FLOAT64",   "mode": "NULLABLE"},
    {"name": "composite_score",  "type": "FLOAT64",   "mode": "NULLABLE"},
    {"name": "scored_at",        "type": "TIMESTAMP", "mode": "NULLABLE"},
]


class BigQueryWriter:
    def __init__(self):
        self._client = None
        self._local_dir = Path("/tmp/commodity_sentiment_local")

        if config.RUN_MODE == "gcp":
            self._init_gcp_client()
        else:
            self._local_dir.mkdir(parents=True, exist_ok=True)
            log.info(f"[DRY-RUN] BigQuery writes → {self._local_dir}")

    def _init_gcp_client(self):
        from google.cloud import bigquery
        self._client = bigquery.Client(project=config.GCP_PROJECT_ID)
        self._ensure_tables()
        log.info(f"BigQuery writer connected to dataset: {config.BQ_DATASET}")

    def _ensure_tables(self):
        from google.cloud import bigquery
        dataset_ref = self._client.dataset(config.BQ_DATASET)
        for table_id, schema_dicts in [
            (config.BQ_TABLE_RAW, RAW_SIGNALS_SCHEMA),
            (config.BQ_TABLE_SCORES, SENTIMENT_SCORES_SCHEMA),
        ]:
            table_ref = dataset_ref.table(table_id)
            try:
                self._client.get_table(table_ref)
            except Exception:
                schema = [
                    bigquery.SchemaField(
                        f["name"], f["type"], mode=f.get("mode", "NULLABLE")
                    )
                    for f in schema_dicts
                ]
                table = bigquery.Table(table_ref, schema=schema)
                self._client.create_table(table)
                log.info(f"Created table: {config.BQ_DATASET}.{table_id}")

    def write_raw(self, rows: list[dict[str, Any]]) -> int:
        """Write raw signal rows. Returns count written."""
        now = datetime.now(timezone.utc).isoformat()
        enriched = [{**r, "ingested_at": now} for r in rows]
        return self._write(config.BQ_TABLE_RAW, enriched)

    def write_scores(self, rows: list[dict[str, Any]]) -> int:
        """Write scored sentiment rows. Returns count written."""
        now = datetime.now(timezone.utc).isoformat()
        enriched = [{**r, "scored_at": now} for r in rows]
        return self._write(config.BQ_TABLE_SCORES, enriched)

    def _write(self, table_id: str, rows: list[dict]) -> int:
        if not rows:
            return 0

        if config.RUN_MODE == "local":
            out_path = self._local_dir / f"{table_id}.jsonl"
            with open(out_path, "a") as f:
                for row in rows:
                    f.write(json.dumps(row, default=str) + "\n")
            log.info(f"[DRY-RUN] Wrote {len(rows)} rows → {out_path}")
            return len(rows)

        from google.cloud import bigquery
        table_ref = self._client.dataset(config.BQ_DATASET).table(table_id)
        errors = self._client.insert_rows_json(table_ref, rows)
        if errors:
            log.error(f"BigQuery insert errors: {errors}")
        else:
            log.info(f"Inserted {len(rows)} rows into {config.BQ_DATASET}.{table_id}")
        return len(rows) - len(errors)
