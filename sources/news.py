"""
sources/news.py — Commodity news ingestion via RSS feeds.

Pulls headlines + summaries from free RSS feeds covering commodity markets.
No API key required. Each item becomes a RawSignal with signal_type="text"
and the raw headline/summary text as payload, ready for FinBERT inference.

Adding more feeds is trivial — just extend the FEEDS dict.
"""

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import NamedTuple

import feedparser
import requests

from .base import BaseSource, RawSignal


class FeedConfig(NamedTuple):
    url: str
    commodity_tags: list[str]   # broad tags for filtering/labeling
    source_label: str


FEEDS: list[FeedConfig] = [
    FeedConfig(
        url="https://feeds.reuters.com/reuters/businessNews",
        commodity_tags=["commodities", "energy", "metals", "agriculture"],
        source_label="reuters_business",
    ),
    FeedConfig(
        url="https://www.mining.com/feed/",
        commodity_tags=["metals", "gold", "copper", "silver"],
        source_label="mining_com",
    ),
    FeedConfig(
        url="https://oilprice.com/rss/main",
        commodity_tags=["crude_oil", "natural_gas", "energy"],
        source_label="oilprice_com",
    ),
    FeedConfig(
        url="https://www.agweb.com/rss.xml",
        commodity_tags=["corn", "wheat", "soybeans", "agriculture"],
        source_label="agweb",
    ),
]

# Keyword → normalized commodity mapping for rough entity extraction
KEYWORD_COMMODITY_MAP: dict[str, str] = {
    "crude": "crude_oil",
    "oil": "crude_oil",
    "brent": "crude_oil",
    "wti": "crude_oil",
    "natural gas": "natural_gas",
    "lng": "natural_gas",
    "gold": "gold",
    "silver": "silver",
    "copper": "copper",
    "corn": "corn",
    "wheat": "wheat",
    "soy": "soybeans",
    "soybean": "soybeans",
    "sugar": "sugar",
    "coffee": "coffee",
}


class NewsSource(BaseSource):
    name = "news_rss"

    def __init__(self, feeds: list[FeedConfig] = FEEDS, timeout: int = 20):
        self.feeds = feeds
        self.timeout = timeout

    def fetch(self) -> list[RawSignal]:
        signals = []
        for feed_cfg in self.feeds:
            try:
                parsed = feedparser.parse(feed_cfg.url)
                for entry in parsed.entries:
                    signal = self._entry_to_signal(entry, feed_cfg)
                    if signal:
                        signals.append(signal)
            except Exception as exc:
                from config import get_logger
                get_logger(self.name).warning(
                    f"Feed {feed_cfg.source_label} failed: {exc}"
                )
        return signals

    def _entry_to_signal(
        self, entry, feed_cfg: FeedConfig
    ) -> RawSignal | None:
        title = getattr(entry, "title", "")
        summary = getattr(entry, "summary", "")
        link = getattr(entry, "link", "")
        text = f"{title}. {summary}".lower()

        # Detect commodity from text
        commodity = self._detect_commodity(text)
        if commodity is None:
            commodity = "general"   # keep anyway; aggregator can filter

        # Parse timestamp
        ts = self._parse_time(entry)

        return RawSignal(
            source=feed_cfg.source_label,
            commodity=commodity,
            timestamp=ts,
            signal_type="text",
            payload={
                "title": title,
                "summary": summary,
                "link": link,
                "feed": feed_cfg.source_label,
            },
            tags=feed_cfg.commodity_tags,
        )

    def _detect_commodity(self, text: str) -> str | None:
        for keyword, commodity in KEYWORD_COMMODITY_MAP.items():
            if keyword in text:
                return commodity
        return None

    @staticmethod
    def _parse_time(entry) -> datetime:
        if hasattr(entry, "published"):
            try:
                return parsedate_to_datetime(entry.published).astimezone(
                    timezone.utc
                )
            except Exception:
                pass
        return datetime.now(timezone.utc)
