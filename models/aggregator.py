"""
models/aggregator.py — Multi-source sentiment aggregation.

Combines three signal types into a single composite score per commodity:

  1. Text sentiment  (FinBERT output, signal_type="text")
  2. Positioning     (CFTC managed money net, signal_type="positioning")
  3. Price momentum  (CME 5-day return, signal_type="price")

Each component is normalized to [-1, +1] then combined via a weighted
linear combination. Weights are configurable and can be learned/adapted
via your bandit/RL framework — the aggregator is intentionally stateless
so it slots in naturally as the reward-generating component in that setup.

Normalization:
  - Text:        already in [-1, 1] from FinBERT (P_pos - P_neg)
  - Positioning: tanh(net_position / scale) — scale is an empirical rolling
                 normalizer (default: 50_000 contracts, adjustable)
  - Momentum:    tanh(5d_return / 0.05) — 5% move maps to ~0.96

Output per commodity:
  composite_score ∈ [-1, 1]
  > 0 → net bullish
  < 0 → net bearish
"""

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from config import get_logger
from sources.base import RawSignal
from models.finbert import FinBERTScorer, SentimentResult

log = get_logger("aggregator")


@dataclass
class CommodityScoreBundle:
    commodity: str
    text_score: float | None = None       # mean FinBERT signed score
    positioning_score: float | None = None  # normalized CoT net
    price_score: float | None = None      # normalized momentum
    composite_score: float | None = None
    n_text: int = 0
    n_positioning: int = 0
    n_price: int = 0
    raw_rows: list[dict] = field(default_factory=list)  # for BQ write


class SentimentAggregator:
    """
    Aggregates a batch of RawSignals into per-commodity composite scores.

    Parameters
    ----------
    weights : dict with keys "text", "positioning", "price"
              Must sum to 1.0. Change these to reflect your signal beliefs.
    positioning_scale : normalizer for managed money net (contracts)
    momentum_scale    : normalizer for 5-day return (fraction)
    """

    DEFAULT_WEIGHTS = {"text": 0.5, "positioning": 0.3, "price": 0.2}

    def __init__(
        self,
        scorer: FinBERTScorer | None = None,
        weights: dict[str, float] | None = None,
        positioning_scale: float = 50_000.0,
        momentum_scale: float = 0.05,
    ):
        self.scorer = scorer or FinBERTScorer()
        self.weights = weights or self.DEFAULT_WEIGHTS
        self.positioning_scale = positioning_scale
        self.momentum_scale = momentum_scale

        assert abs(sum(self.weights.values()) - 1.0) < 1e-6, \
            "Weights must sum to 1.0"

    def process(self, signals: list[RawSignal]) -> list[CommodityScoreBundle]:
        """
        Main entry point. Takes all raw signals, returns one bundle per
        commodity with composite score and row data ready for BQ write.
        """
        by_commodity: dict[str, list[RawSignal]] = defaultdict(list)
        for sig in signals:
            by_commodity[sig.commodity].append(sig)

        bundles = []
        for commodity, sigs in by_commodity.items():
            bundle = self._aggregate_commodity(commodity, sigs)
            bundles.append(bundle)

        return bundles

    def _aggregate_commodity(
        self, commodity: str, signals: list[RawSignal]
    ) -> CommodityScoreBundle:
        bundle = CommodityScoreBundle(commodity=commodity)

        text_sigs = [s for s in signals if s.signal_type == "text"]
        pos_sigs = [s for s in signals if s.signal_type == "positioning"]
        price_sigs = [s for s in signals if s.signal_type == "price"]

        # ── Text: batch FinBERT ───────────────────────────────────────────────
        if text_sigs:
            texts = [
                f"{s.payload.get('title', '')}. {s.payload.get('summary', '')}"
                for s in text_sigs
            ]
            results: list[SentimentResult] = self.scorer.score_batch(texts)
            bundle.text_score = sum(r.score for r in results) / len(results)
            bundle.n_text = len(results)

            for sig, res in zip(text_sigs, results):
                bundle.raw_rows.append({
                    **sig.to_dict(),
                    "text": res.text_truncated,
                    "sentiment_label": res.label,
                    "sentiment_score": res.score,
                    "positioning_net": None,
                    "price_momentum": None,
                    "composite_score": None,   # filled after aggregation
                })

        # ── Positioning: CFTC CoT ─────────────────────────────────────────────
        if pos_sigs:
            nets = [
                s.payload.get("managed_money_net")
                for s in pos_sigs
                if s.payload.get("managed_money_net") is not None
            ]
            if nets:
                avg_net = sum(nets) / len(nets)
                bundle.positioning_score = math.tanh(avg_net / self.positioning_scale)
                bundle.n_positioning = len(nets)

                for sig in pos_sigs:
                    bundle.raw_rows.append({
                        **sig.to_dict(),
                        "text": None,
                        "sentiment_label": None,
                        "sentiment_score": None,
                        "positioning_net": sig.payload.get("managed_money_net"),
                        "price_momentum": None,
                        "composite_score": None,
                    })

        # ── Price: momentum ───────────────────────────────────────────────────
        if price_sigs:
            moms = [
                s.payload.get("momentum_5d")
                for s in price_sigs
                if s.payload.get("momentum_5d") is not None
            ]
            if moms:
                avg_mom = sum(moms) / len(moms)
                bundle.price_score = math.tanh(avg_mom / self.momentum_scale)
                bundle.n_price = len(moms)

                for sig in price_sigs:
                    bundle.raw_rows.append({
                        **sig.to_dict(),
                        "text": None,
                        "sentiment_label": None,
                        "sentiment_score": None,
                        "positioning_net": None,
                        "price_momentum": sig.payload.get("momentum_5d"),
                        "composite_score": None,
                    })

        # ── Composite ─────────────────────────────────────────────────────────
        bundle.composite_score = self._compute_composite(bundle)
        # Back-fill composite into all rows
        for row in bundle.raw_rows:
            row["composite_score"] = bundle.composite_score

        log.info(
            f"[{commodity}] composite={bundle.composite_score:.4f} "
            f"(text={bundle.text_score}, pos={bundle.positioning_score}, "
            f"price={bundle.price_score})"
        )
        return bundle

    def _compute_composite(self, b: CommodityScoreBundle) -> float | None:
        components = {}
        if b.text_score is not None:
            components["text"] = b.text_score
        if b.positioning_score is not None:
            components["positioning"] = b.positioning_score
        if b.price_score is not None:
            components["price"] = b.price_score

        if not components:
            return None

        # Re-normalize weights to only available components
        available_weight = sum(self.weights[k] for k in components)
        composite = sum(
            self.weights[k] / available_weight * v
            for k, v in components.items()
        )
        return round(composite, 6)
