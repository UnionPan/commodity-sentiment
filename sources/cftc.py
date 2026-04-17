"""
sources/cftc.py — CFTC Commitment of Traders (CoT) report ingestion.

CFTC publishes weekly CoT reports every Friday ~3:30pm ET covering futures
and options positions. We pull the "Disaggregated Futures Only" report which
breaks out:
  - Producer/Merchant/Processor/User (commercial hedgers)
  - Swap Dealers
  - Managed Money (specs / hedge funds)  ← primary sentiment signal
  - Other Reportables

Data is free, no API key required. Published as a ZIP of CSVs at:
  https://www.cftc.gov/dea/newcot/deahistfo.zip  (historical)
  https://www.cftc.gov/dea/newcot/f_disagg.txt    (current year, txt/csv)

The net positioning of Managed Money (long - short) is the standard
sentiment proxy used in commodity markets.
"""

import io
import zipfile
from datetime import datetime, timezone

import pandas as pd
import requests

from .base import BaseSource, RawSignal

# Commodities we care about: maps CFTC "Market and Exchange Names" substrings
# to our normalized commodity names
COMMODITY_MAP: dict[str, str] = {
    "CRUDE OIL": "crude_oil",
    "NATURAL GAS": "natural_gas",
    "GOLD": "gold",
    "SILVER": "silver",
    "COPPER": "copper",
    "CORN": "corn",
    "WHEAT": "wheat",
    "SOYBEANS": "soybeans",
    "SUGAR": "sugar",
    "COFFEE": "coffee",
}

CFTC_DISAGG_URL = "https://www.cftc.gov/dea/newcot/f_disagg.txt"


class CFTCSource(BaseSource):
    name = "cftc"

    def __init__(self, url: str = CFTC_DISAGG_URL):
        self.url = url

    def fetch(self) -> list[RawSignal]:
        resp = requests.get(self.url, timeout=30)
        resp.raise_for_status()

        df = pd.read_csv(
            io.StringIO(resp.text),
            low_memory=False,
        )

        # Normalize column names
        df.columns = [c.strip() for c in df.columns]

        signals = []
        for _, row in df.iterrows():
            market_name = str(row.get("Market and Exchange Names", "")).upper()
            commodity = self._match_commodity(market_name)
            if commodity is None:
                continue

            # Parse report date
            report_date_str = str(row.get("As of Date in Form YYYY-MM-DD", ""))
            try:
                ts = datetime.strptime(report_date_str, "%Y-%m-%d").replace(
                    tzinfo=timezone.utc
                )
            except ValueError:
                ts = datetime.now(timezone.utc)

            # Core positioning data
            mm_long = self._safe_int(row.get("M Money Positions Long (All)"))
            mm_short = self._safe_int(row.get("M Money Positions Short (All)"))
            mm_net = mm_long - mm_short if (mm_long and mm_short) else None

            comm_long = self._safe_int(row.get("Prod Merc Positions Long (All)"))
            comm_short = self._safe_int(row.get("Prod Merc Positions Short (All)"))

            signals.append(
                RawSignal(
                    source=self.name,
                    commodity=commodity,
                    timestamp=ts,
                    signal_type="positioning",
                    payload={
                        "market_name": market_name,
                        "managed_money_long": mm_long,
                        "managed_money_short": mm_short,
                        "managed_money_net": mm_net,
                        "commercial_long": comm_long,
                        "commercial_short": comm_short,
                        "open_interest": self._safe_int(row.get("Open Interest (All)")),
                    },
                    tags=["cot", "weekly", "positioning"],
                )
            )

        return signals

    def _match_commodity(self, market_name: str) -> str | None:
        for key, val in COMMODITY_MAP.items():
            if key in market_name:
                return val
        return None

    @staticmethod
    def _safe_int(val) -> int | None:
        try:
            return int(str(val).replace(",", ""))
        except (ValueError, TypeError):
            return None
