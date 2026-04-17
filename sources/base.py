"""
sources/base.py — Abstract base class for all data sources.

Every source must implement fetch() which returns a list of raw signal dicts.
The schema is intentionally loose here; downstream validation happens in the
pipeline layer before writing to BigQuery.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass
class RawSignal:
    """
    Canonical representation of one unit of raw data from any source.

    Fields
    ------
    source      : identifier string, e.g. "cftc", "reuters_rss", "cme_futures"
    commodity   : normalized commodity name, e.g. "crude_oil", "gold", "wheat"
    timestamp   : UTC datetime of the original data point
    payload     : source-specific dict — headlines, numeric positions, etc.
    signal_type : "text" | "positioning" | "price"
    """
    source: str
    commodity: str
    timestamp: datetime
    payload: dict[str, Any]
    signal_type: str = "text"
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "commodity": self.commodity,
            "timestamp": self.timestamp.isoformat(),
            "payload": self.payload,
            "signal_type": self.signal_type,
            "tags": self.tags,
        }


class BaseSource(ABC):
    """
    All data sources inherit from this. Subclasses only need to implement
    fetch(); the run() method wraps it with logging and error handling.
    """

    name: str = "base"

    @abstractmethod
    def fetch(self) -> list[RawSignal]:
        """Pull data from the source, return a list of RawSignal objects."""
        ...

    def run(self) -> list[RawSignal]:
        from config import get_logger
        log = get_logger(self.name)
        log.info(f"Fetching from source: {self.name}")
        try:
            signals = self.fetch()
            log.info(f"Got {len(signals)} signals from {self.name}")
            return signals
        except Exception as exc:
            log.error(f"Source {self.name} failed: {exc}", exc_info=True)
            return []
