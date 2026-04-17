"""
models/finbert.py — FinBERT sentiment inference wrapper.

FinBERT (ProsusAI/finbert) is a BERT model fine-tuned on financial text.
Output labels: positive | negative | neutral
Output scores: softmax probabilities over the three classes.

We expose a single scored_sentiment() that returns:
  - label: "positive" | "negative" | "neutral"
  - score: float in [-1, 1], where:
      +1 = fully positive
      -1 = fully negative
       0 = neutral or balanced

The signed score is computed as: P(positive) - P(negative),
which is a natural continuous sentiment index compatible with
your online aggregation / bandit formulations downstream.

Model is loaded lazily on first call to avoid import-time GPU allocation.
"""

from dataclasses import dataclass
from functools import cached_property

import config
from config import get_logger

log = get_logger("finbert")


@dataclass
class SentimentResult:
    label: str          # "positive" | "negative" | "neutral"
    score: float        # signed: P(pos) - P(neg) ∈ [-1, 1]
    prob_positive: float
    prob_negative: float
    prob_neutral: float
    text_truncated: str  # first 512 chars fed to model


class FinBERTScorer:
    """
    Wraps HuggingFace pipeline for FinBERT inference.
    Batched scoring supported for throughput efficiency.
    """

    MAX_TOKENS = 512   # BERT hard limit

    def __init__(self, model_name: str | None = None, device: int = -1):
        """
        Parameters
        ----------
        model_name : HuggingFace model id or local path.
                     Defaults to config.FINBERT_MODEL ("ProsusAI/finbert").
        device     : -1 = CPU, 0 = first GPU. For this scale, CPU is fine.
        """
        self.model_name = model_name or config.FINBERT_MODEL
        self.device = device
        self._pipeline = None   # lazy load

    @property
    def pipeline(self):
        if self._pipeline is None:
            log.info(f"Loading FinBERT model: {self.model_name} (device={self.device})")
            from transformers import pipeline
            self._pipeline = pipeline(
                "text-classification",
                model=self.model_name,
                tokenizer=self.model_name,
                top_k=None,          # return all 3 class probabilities
                device=self.device,
                truncation=True,
                max_length=self.MAX_TOKENS,
            )
            log.info("FinBERT model loaded.")
        return self._pipeline

    def score(self, text: str) -> SentimentResult:
        """Score a single text string."""
        text_clean = text.strip()[:2000]   # rough pre-truncation for speed
        results = self.pipeline([text_clean])[0]
        return self._parse_result(results, text_clean)

    def score_batch(self, texts: list[str], batch_size: int = 16) -> list[SentimentResult]:
        """Score a batch of texts. More efficient than calling score() in a loop."""
        cleaned = [t.strip()[:2000] for t in texts]
        all_results = self.pipeline(cleaned, batch_size=batch_size)
        return [self._parse_result(r, t) for r, t in zip(all_results, cleaned)]

    @staticmethod
    def _parse_result(raw: list[dict], text: str) -> SentimentResult:
        """
        raw is a list of dicts like:
          [{"label": "positive", "score": 0.82}, {"label": "negative", "score": 0.10}, ...]
        """
        probs = {item["label"].lower(): item["score"] for item in raw}
        p_pos = probs.get("positive", 0.0)
        p_neg = probs.get("negative", 0.0)
        p_neu = probs.get("neutral", 0.0)

        signed_score = round(p_pos - p_neg, 6)
        label = max(probs, key=probs.get)

        return SentimentResult(
            label=label,
            score=signed_score,
            prob_positive=round(p_pos, 6),
            prob_negative=round(p_neg, 6),
            prob_neutral=round(p_neu, 6),
            text_truncated=text[:200],
        )
