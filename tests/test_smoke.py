"""
tests/test_smoke.py — Smoke tests for commodity-sentiment pipeline.

No network calls, no GCP, no model loading.
Fast enough to run on every pre-push hook.
"""

import os
import pytest

# Ensure local mode before any project imports
os.environ.setdefault("GCP_PROJECT_ID", "commodity-sentiment-bot")
os.environ.setdefault("RUN_MODE", "local")

from datetime import datetime, timezone
from sources.base import RawSignal


# ── RawSignal ─────────────────────────────────────────────────────────────────

class TestRawSignal:
    def test_to_dict_keys(self):
        sig = RawSignal(
            source="test", commodity="gold",
            timestamp=datetime(2024, 1, 1, tzinfo=timezone.utc),
            payload={"price": 2000.0}, signal_type="price",
        )
        d = sig.to_dict()
        assert set(d.keys()) == {"source", "commodity", "timestamp", "payload", "signal_type", "tags"}

    def test_to_dict_values(self):
        sig = RawSignal(
            source="cftc", commodity="crude_oil",
            timestamp=datetime(2024, 6, 1, tzinfo=timezone.utc),
            payload={"managed_money_net": 12345}, signal_type="positioning",
        )
        d = sig.to_dict()
        assert d["source"] == "cftc"
        assert d["commodity"] == "crude_oil"
        assert d["signal_type"] == "positioning"
        assert d["payload"]["managed_money_net"] == 12345

    def test_tags_default_empty(self):
        sig = RawSignal(
            source="test", commodity="wheat",
            timestamp=datetime.now(timezone.utc), payload={}
        )
        assert sig.tags == []

    def test_tags_preserved(self):
        sig = RawSignal(
            source="test", commodity="gold",
            timestamp=datetime.now(timezone.utc),
            payload={}, tags=["weekly", "cot"],
        )
        assert "weekly" in sig.to_dict()["tags"]


# ── Config ────────────────────────────────────────────────────────────────────

class TestConfig:
    def test_project_id(self):
        import config
        assert config.GCP_PROJECT_ID == "commodity-sentiment-bot"

    def test_run_mode_local(self):
        import config
        assert config.RUN_MODE == "local"

    def test_bq_defaults(self):
        import config
        assert config.BQ_DATASET == "commodity_sentiment"
        assert config.BQ_TABLE_RAW == "raw_signals"
        assert config.BQ_TABLE_SCORES == "sentiment_scores"

    def test_get_logger_returns_logger(self):
        import logging
        from config import get_logger
        log = get_logger("test_logger")
        assert isinstance(log, logging.Logger)


# ── Publisher (dry-run) ───────────────────────────────────────────────────────

class TestPublisher:
    def test_publish_returns_none_in_local_mode(self):
        from pipeline.publisher import PubSubPublisher
        pub = PubSubPublisher(topic_id="test-topic")
        result = pub.publish({"commodity": "gold", "score": 0.42})
        assert result is None

    def test_publish_batch_returns_list(self):
        from pipeline.publisher import PubSubPublisher
        pub = PubSubPublisher(topic_id="test-topic")
        payloads = [{"n": i} for i in range(5)]
        results = pub.publish_batch(payloads)
        assert len(results) == 5
        assert all(r is None for r in results)


# ── CFTC Source ───────────────────────────────────────────────────────────────

class TestCFTCSource:
    def test_commodity_matching_crude(self):
        from sources.cftc import CFTCSource
        src = CFTCSource()
        assert src._match_commodity("CRUDE OIL, LIGHT SWEET - NYMEX") == "crude_oil_wti"

    def test_commodity_matching_gold(self):
        from sources.cftc import CFTCSource
        src = CFTCSource()
        assert src._match_commodity("GOLD - COMEX") == "gold"

    def test_commodity_matching_wheat(self):
        from sources.cftc import CFTCSource
        src = CFTCSource()
        assert src._match_commodity("WHEAT-SRW - CBOT") == "wheat_srw"

    def test_commodity_matching_unknown(self):
        from sources.cftc import CFTCSource
        src = CFTCSource()
        assert src._match_commodity("EURODOLLAR - CME") is None

    def test_safe_int_normal(self):
        from sources.cftc import CFTCSource
        assert CFTCSource._safe_int("12,345") == 12345

    def test_safe_int_negative(self):
        from sources.cftc import CFTCSource
        assert CFTCSource._safe_int("-5000") == -5000

    def test_safe_int_invalid(self):
        from sources.cftc import CFTCSource
        assert CFTCSource._safe_int("N/A") is None

    def test_safe_int_none(self):
        from sources.cftc import CFTCSource
        assert CFTCSource._safe_int(None) is None


# ── News Source ───────────────────────────────────────────────────────────────

class TestNewsSource:
    def setup_method(self):
        from sources.news import NewsSource
        self.src = NewsSource(feeds=[])   # no feeds; unit-test helpers only

    def test_detect_crude(self):
        assert self.src._detect_commodity("crude oil inventory draw surprises") == "crude_oil_wti"

    def test_detect_gold(self):
        assert self.src._detect_commodity("gold hits record high on dollar weakness") == "gold"

    def test_detect_soybeans(self):
        assert self.src._detect_commodity("soybean exports surge amid china demand") == "soybeans"

    def test_detect_wheat(self):
        assert self.src._detect_commodity("wheat prices rally on ukraine supply fears") == "wheat_srw"

    def test_detect_none(self):
        assert self.src._detect_commodity("federal reserve holds rates steady") is None

    def test_detect_natural_gas(self):
        assert self.src._detect_commodity("lng shipments from qatar increase") == "natural_gas"


# ── FinBERT scorer (static parse, no model load) ──────────────────────────────

class TestFinBERTParser:
    def _make_raw(self, pos, neg, neu):
        return [
            {"label": "positive", "score": pos},
            {"label": "negative", "score": neg},
            {"label": "neutral",  "score": neu},
        ]

    def test_positive_label(self):
        from models.finbert import FinBERTScorer
        r = FinBERTScorer._parse_result(self._make_raw(0.8, 0.1, 0.1), "text")
        assert r.label == "positive"

    def test_negative_label(self):
        from models.finbert import FinBERTScorer
        r = FinBERTScorer._parse_result(self._make_raw(0.05, 0.9, 0.05), "text")
        assert r.label == "negative"

    def test_neutral_label(self):
        from models.finbert import FinBERTScorer
        r = FinBERTScorer._parse_result(self._make_raw(0.1, 0.1, 0.8), "text")
        assert r.label == "neutral"

    def test_signed_score_range(self):
        from models.finbert import FinBERTScorer
        r = FinBERTScorer._parse_result(self._make_raw(0.8, 0.1, 0.1), "text")
        assert -1.0 <= r.score <= 1.0

    def test_signed_score_value(self):
        from models.finbert import FinBERTScorer
        r = FinBERTScorer._parse_result(self._make_raw(0.8, 0.1, 0.1), "text")
        assert abs(r.score - 0.7) < 1e-4   # P(pos) - P(neg) = 0.8 - 0.1

    def test_balanced_score_near_zero(self):
        from models.finbert import FinBERTScorer
        r = FinBERTScorer._parse_result(self._make_raw(0.33, 0.33, 0.34), "text")
        assert abs(r.score) < 0.01

    def test_text_truncation(self):
        from models.finbert import FinBERTScorer
        long_text = "gold " * 500
        r = FinBERTScorer._parse_result(self._make_raw(0.5, 0.3, 0.2), long_text)
        assert len(r.text_truncated) <= 200


# ── Aggregator (no model load) ────────────────────────────────────────────────

class TestAggregator:
    def test_weights_must_sum_to_one(self):
        from models.aggregator import SentimentAggregator
        from models.finbert import FinBERTScorer
        with pytest.raises(AssertionError):
            SentimentAggregator(
                scorer=FinBERTScorer(),
                weights={"text": 0.5, "positioning": 0.5, "price": 0.5}
            )

    def test_composite_with_all_components(self):
        from models.aggregator import SentimentAggregator, CommodityScoreBundle
        agg = SentimentAggregator.__new__(SentimentAggregator)
        agg.weights = {"text": 0.5, "positioning": 0.3, "price": 0.2}

        b = CommodityScoreBundle(commodity="gold")
        b.text_score = 0.6
        b.positioning_score = 0.4
        b.price_score = 0.2

        score = agg._compute_composite(b)
        expected = 0.5 * 0.6 + 0.3 * 0.4 + 0.2 * 0.2
        assert abs(score - expected) < 1e-5

    def test_composite_missing_price(self):
        from models.aggregator import SentimentAggregator, CommodityScoreBundle
        agg = SentimentAggregator.__new__(SentimentAggregator)
        agg.weights = {"text": 0.5, "positioning": 0.3, "price": 0.2}

        b = CommodityScoreBundle(commodity="gold")
        b.text_score = 1.0
        b.positioning_score = 1.0
        b.price_score = None   # missing

        score = agg._compute_composite(b)
        # Re-normalized: text=0.5/0.8, pos=0.3/0.8
        expected = (0.5 / 0.8) * 1.0 + (0.3 / 0.8) * 1.0
        assert abs(score - expected) < 1e-5

    def test_composite_all_missing_returns_none(self):
        from models.aggregator import SentimentAggregator, CommodityScoreBundle
        agg = SentimentAggregator.__new__(SentimentAggregator)
        agg.weights = {"text": 0.5, "positioning": 0.3, "price": 0.2}

        b = CommodityScoreBundle(commodity="gold")
        assert agg._compute_composite(b) is None

    def test_composite_score_in_range(self):
        from models.aggregator import SentimentAggregator, CommodityScoreBundle
        import math
        agg = SentimentAggregator.__new__(SentimentAggregator)
        agg.weights = {"text": 0.5, "positioning": 0.3, "price": 0.2}

        b = CommodityScoreBundle(commodity="crude_oil")
        b.text_score = -0.9
        b.positioning_score = math.tanh(-80000 / 50000)
        b.price_score = math.tanh(-0.07 / 0.05)

        score = agg._compute_composite(b)
        assert -1.0 <= score <= 1.0
