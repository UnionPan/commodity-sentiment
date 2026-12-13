"""
sources/news.py — Commodity news ingestion via RSS feeds.

Pulls headlines + summaries from free RSS feeds covering commodity markets.
No API key required. Each item becomes a RawSignal with signal_type="text"
and the raw headline/summary text as payload, ready for FinBERT inference.

Adding more feeds is trivial — just extend the FEEDS dict.
"""

import re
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

# Keyword → normalized commodity mapping for rough entity extraction.
#
# Ordering matters: first match wins. Put SPECIFIC keywords before generic
# ones so e.g. "brent" hits crude_oil_brent before "oil" falls through to
# crude_oil_wti, and "spring wheat" resolves to wheat_hrs before "wheat"
# drops to wheat_srw (CBOT Chicago is the default contract for that name).
#
# Slugs here must match the canonical slugs emitted by sources/cftc.py and
# sources/cme.py (FUTURES_MAP) so aggregator buckets line up.
KEYWORD_COMMODITY_MAP: dict[str, str] = {
    # Energy — specific compounds MUST come before generic "oil"
    # because we match word-bounded keywords in insertion order.
    "heating oil":              "heating_oil",
    "distillate":               "heating_oil",
    "soybean oil":              "soybean_oil",    # anchor before "oil"
    "soy oil":                  "soybean_oil",
    "brent":                    "crude_oil_brent",
    "wti":                      "crude_oil_wti",
    "west texas intermediate":  "crude_oil_wti",
    "crude":                    "crude_oil_wti",
    "oil price":                "crude_oil_wti",
    "oil":                      "crude_oil_wti",   # generic fallback
    "gasoline":                 "rbob_gasoline",
    "rbob":                     "rbob_gasoline",
    "natural gas":              "natural_gas",
    "lng":                      "natural_gas",
    "henry hub":                "natural_gas",
    # Metals
    "platinum":                 "platinum",
    "palladium":                "palladium",
    "gold":                     "gold",
    "silver":                   "silver",
    "copper":                   "copper",
    # Grains — most specific wheat grade first
    "hard red winter":          "wheat_hrw",
    "hrw wheat":                "wheat_hrw",
    "hard red spring":          "wheat_hrs",
    "spring wheat":             "wheat_hrs",
    "soft red winter":          "wheat_srw",
    "chicago wheat":            "wheat_srw",
    "wheat":                    "wheat_srw",   # default to CBOT SRW
    # "soybean oil" / "soy oil" are defined up in Energy (above "oil") so
    # they resolve correctly with first-match-wins.
    "soybean meal":             "soybean_meal",
    "soy meal":                 "soybean_meal",
    "soybean":                  "soybeans",
    "soybeans":                 "soybeans",
    "soy":                      "soybeans",
    "corn":                     "corn",
    "maize":                    "corn",
    "oats":                     "oats",
    "rice":                     "rough_rice",
    # Softs
    "sugar":                    "sugar",
    "coffee":                   "coffee",
    "arabica":                  "coffee",
    "robusta":                  "coffee",
    "cocoa":                    "cocoa",
    "cotton":                   "cotton",
    "orange juice":             "orange_juice",
    # Livestock
    "feeder cattle":            "feeder_cattle",
    "live cattle":              "live_cattle",
    "lean hogs":                "lean_hogs",
    # Other
    "lumber":                   "lumber",
    "class iii milk":           "milk_cl3",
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
        """
        Match keywords with word boundaries (regex \\b) so:
          - "oil" does NOT match inside "heating oil" or "soybean oil"
          - "rice" does NOT match inside "prices"
          - first hit in dict-order still wins
        Multi-word keys like "natural gas" still work because \\b anchors
        only at the start and end of the phrase.
        """
        for keyword, commodity in self._compiled_patterns:
            if keyword.search(text):
                return commodity
        return None

    # Class-level cache of compiled patterns. `_compiled_patterns` is a list
    # of (compiled_regex, commodity) tuples in KEYWORD_COMMODITY_MAP order,
    # so first-match-wins is preserved.
    _compiled_patterns = [
        (re.compile(rf"\b{re.escape(kw)}\b", re.IGNORECASE), slug)
        for kw, slug in KEYWORD_COMMODITY_MAP.items()
    ]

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
