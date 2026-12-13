# Deploying the commodity-sentiment pipeline to GCP

Target topology:

```
Cloud Scheduler (Fri 17:00 ET)
          │
          ▼
Cloud Run Job  ──► Pub/Sub topics (raw-news-feed, sentiment-scores)
(runner.py)      ──► BigQuery (commodity_sentiment.*)
                 ──► GCS bucket (archive)
```

The job is a single container that runs `python runner.py --source all` with
`RUN_MODE=gcp`. All GCP clients authenticate via the attached service account
identity — no JSON key needed at runtime.

## Files in this folder

| File | Purpose |
|------|---------|
| `env.sh` | Shared variables (project, region, names). Source-only, not executed. |
| `preflight.sh` | Read-only audit. Answers "what's already set up?" |
| `infra.sh` | Idempotent create/verify: Artifact Registry, GCS, Pub/Sub, BQ, IAM. |
| `deploy.sh` | Cloud Build → push → deploy Cloud Run Job → create/update Scheduler. |
| `smoke.sh` | Execute the job once and read the 20 most recent BQ rows. |

## First-time run

From the repo root:

```bash
chmod +x deploy/*.sh

# 1. See what's already set up (read-only).
./deploy/preflight.sh

# 2. Create the missing resources. Safe to re-run.
./deploy/infra.sh

# 3. Build the image (~5 min in Cloud Build the first time — FinBERT + torch
#    are ~1.5GB unpacked) and deploy the Cloud Run Job + Scheduler.
./deploy/deploy.sh

# 4. Trigger one execution and check that rows land in BigQuery.
./deploy/smoke.sh
```

After step 3, the weekly schedule is live: `0 17 * * 5` America/New_York
(5:00 PM ET every Friday, ~90 minutes after the CFTC CoT release).

## Re-deploys

```bash
# Code-only change: rebuild and redeploy, keep scheduler untouched.
SKIP_SCHEDULER=1 ./deploy/deploy.sh

# Scheduler-only change (edit SCHEDULER_CRON in env.sh first): reuse image.
SKIP_BUILD=1 ./deploy/deploy.sh
```

## Overriding variables

Every value in `env.sh` is behind `${VAR:-default}`, so you can override
without editing the file:

```bash
REGION=us-east1 ./deploy/preflight.sh
JOB_MEMORY=8Gi ./deploy/deploy.sh
```

## Why Cloud Run Job (not Cloud Functions)

- **FinBERT + torch** is ~1.5 GB in memory. That fits in a Cloud Run Job at
  4 GiB trivially, but is awkward for Cloud Functions Gen2 (2 GiB soft cap and
  much slower cold starts).
- **Batch semantics.** Your `runner.py` is a single linear pipeline: fetch →
  score → write. A Cloud Run Job matches that shape exactly. Cloud Functions
  would force a split into 3 handlers stitched together by Pub/Sub, which is
  over-engineered for a weekly batch.
- **Cost.** The job only bills while running. One execution per week ≈ a few
  minutes of 2 vCPU / 4 GiB — pennies per month.
- **Easy local parity.** The same container runs identically locally with
  `docker run` — useful when iterating on the aggregator or FinBERT wrapper.

## What to change if you add sources

1. Add the new source under `sources/`, register it in `sources/__init__.py`
   and in `runner.collect_signals`.
2. If the source needs a secret (API key), put it in Secret Manager and add
   `--set-secrets="VAR=secret:latest"` to the `COMMON_ARGS` array in
   `deploy.sh`.
3. Rebuild: `./deploy/deploy.sh`.

## Useful commands

```bash
# Tail logs of the last execution
EXEC=$(gcloud run jobs executions list \
  --job="$JOB_NAME" --region="$REGION" --limit=1 \
  --format='value(metadata.name)')
gcloud beta run jobs executions logs read "$EXEC" --region="$REGION"

# Manually trigger (doesn't wait for the scheduler)
gcloud run jobs execute "$JOB_NAME" --region="$REGION" --wait

# Pause/resume the weekly schedule
gcloud scheduler jobs pause  "$SCHEDULER_NAME" --location="$REGION"
gcloud scheduler jobs resume "$SCHEDULER_NAME" --location="$REGION"
```
