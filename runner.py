"""
runner.py — Local development entrypoint for the commodity sentiment pipeline.

Usage:
  python runner.py                    # run all sources, score, write locally
  python runner.py --source cftc      # run only CFTC source
  python runner.py --source news
  python runner.py --source cme
  python runner.py --dry-run          # skip BQ write, just print scores
  python runner.py --no-nlp           # skip FinBERT (fast check of sources)

In RUN_MODE=local (default in .env), nothing hits GCP — all output goes to
/tmp/commodity_sentiment_local/*.jsonl and stdout.
"""

import argparse
import sys
from datetime import datetime, timezone

import config
from config import get_logger
from sources import CFTCSource, NewsSource, CMESource, GDELTSource
from sources.base import RawSignal
from models.finbert import FinBERTScorer
from models.aggregator import SentimentAggregator
from pipeline.publisher import PubSubPublisher
from pipeline.bigquery_writer import BigQueryWriter

log = get_logger("runner")


def parse_args():
    parser = argparse.ArgumentParser(description="Commodity Sentiment Pipeline")
    parser.add_argument(
        "--source",
        choices=["cftc", "news", "cme", "gdelt", "all"],
        default="all",
        help="Which data source(s) to run",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print scores to stdout but skip BigQuery write",
    )
    parser.add_argument(
        "--no-nlp",
        action="store_true",
        help="Skip FinBERT inference (useful for debugging sources/pipeline)",
    )
    return parser.parse_args()


def collect_signals(source_name: str) -> list[RawSignal]:
    signals: list[RawSignal] = []

    if source_name in ("cftc", "all"):
        log.info("── Running CFTC source ──")
        signals += CFTCSource().run()

    if source_name in ("news", "all"):
        log.info("── Running News RSS source ──")
        signals += NewsSource().run()

    if source_name in ("cme", "all"):
        log.info("── Running CME/yfinance source ──")
        signals += CMESource().run()

    if source_name in ("gdelt", "all"):
        log.info("── Running GDELT source ──")
        signals += GDELTSource().run()

    return signals


def main():
    args = parse_args()
    start_time = datetime.now(timezone.utc)
    log.info(f"Pipeline run started | mode={config.RUN_MODE} | source={args.source}")

    # ── 1. Collect raw signals ─────────────────────────────────────────────
    signals = collect_signals(args.source)
    log.info(f"Total raw signals collected: {len(signals)}")

    if not signals:
        log.warning("No signals collected. Exiting.")
        sys.exit(0)

    # ── 2. Publish raw signals to Pub/Sub (or dry-run log) ─────────────────
    publisher = PubSubPublisher(topic_id=config.PUBSUB_TOPIC_RAW)
    publisher.publish_batch([s.to_dict() for s in signals])

    # ── 3. NLP scoring + aggregation ───────────────────────────────────────
    if args.no_nlp:
        log.info("--no-nlp flag set, skipping FinBERT inference")
        bundles = []
    else:
        scorer = FinBERTScorer()
        aggregator = SentimentAggregator(scorer=scorer)
        bundles = aggregator.process(signals)

        log.info(f"\n{'─'*60}")
        log.info("COMPOSITE SENTIMENT SCORES")
        log.info(f"{'─'*60}")
        for b in sorted(bundles, key=lambda x: x.composite_score or 0, reverse=True):
            score_str = f"{b.composite_score:+.4f}" if b.composite_score is not None else "  N/A"
            log.info(
                f"  {b.commodity:<20} {score_str}  "
                f"(text={b.n_text}, pos={b.n_positioning}, price={b.n_price})"
            )
        log.info(f"{'─'*60}\n")

    # ── 4. Write to BigQuery ────────────────────────────────────────────────
    if args.dry_run:
        log.info("--dry-run: skipping BigQuery write")
    elif bundles:
        bq = BigQueryWriter()
        all_rows = [row for b in bundles for row in b.raw_rows]
        written = bq.write_scores(all_rows)
        log.info(f"Wrote {written} rows to BigQuery")

    elapsed = (datetime.now(timezone.utc) - start_time).total_seconds()
    log.info(f"Pipeline run complete in {elapsed:.1f}s")


if __name__ == "__main__":
    main()
