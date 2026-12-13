"""
sources/cftc.py — CFTC Commitment of Traders (CoT) report ingestion.

CFTC publishes weekly CoT reports every Friday ~3:30pm ET covering futures
and options positions. We pull the "Disaggregated Futures Only" report which
breaks out:
  - Producer/Merchant/Processor/User (commercial hedgers)
  - Swap Dealers
  - Managed Money (specs / hedge funds)  ← primary sentiment signal
  - Other Reportables

Data is free, no API key required. Published as a CSV (no header row) at:
  https://www.cftc.gov/dea/newcot/f_disagg.txt  (current year, futures only)

Column layout (positional, confirmed from live file):
  0  : Market and Exchange Name
  2  : Report Date (YYYY-MM-DD)
  7  : Open Interest (All)
  8  : Prod/Merc Long (All)
  9  : Prod/Merc Short (All)
  13 : Managed Money Long (All)
  14 : Managed Money Short (All)
  15 : Managed Money Spread (All)

The net positioning of Managed Money (long - short) is the standard
sentiment proxy used in commodity markets.
"""

import io
from datetime import datetime, timezone

import pandas as pd
import requests

from .base import BaseSource, RawSignal

# Commodities we care about: maps CFTC market name substrings → normalized names.
#
# IMPORTANT: ordering matters. _match_commodity returns on the FIRST key whose
# substring appears in the market name, so more specific keys must come BEFORE
# their generic forms. Examples:
#   "SOYBEAN OIL" must be matched before "SOYBEAN"
#   "WHEAT-HRW" must be matched before any unqualified "WHEAT" entry
#   "BRENT" disambiguated explicitly so it doesn't fall into "crude_oil" generic.
#
# Market-name strings here are the verbatim substrings as they appear in the
# CFTC f_disagg.txt rows (already uppercased downstream before matching).
COMMODITY_MAP: dict[str, str] = {
    # ── Energy ──────────────────────────────────────────────────────────────
    "CRUDE OIL, BRENT":           "crude_oil_brent",
    "BRENT CRUDE":                "crude_oil_brent",
    "CRUDE OIL, LIGHT SWEET":     "crude_oil_wti",
    "WTI FINANCIAL":              "crude_oil_wti",
    "CRUDE OIL":                  "crude_oil_wti",   # generic fallback (legacy alias)
    "NATURAL GAS":                "natural_gas",
    "NY HARBOR ULSD":             "heating_oil",
    "#2 HEATING OIL":             "heating_oil",
    "RBOB GASOLINE":              "rbob_gasoline",
    "GASOLINE BLENDSTOCK":        "rbob_gasoline",

    # ── Metals ──────────────────────────────────────────────────────────────
    "GOLD":                       "gold",
    "SILVER":                     "silver",
    "COPPER":                     "copper",
    "PLATINUM":                   "platinum",
    "PALLADIUM":                  "palladium",

    # ── Grains (specific wheat / soy variants first) ────────────────────────
    "WHEAT-SRW":                  "wheat_srw",
    "WHEAT-HRW":                  "wheat_hrw",
    "WHEAT-HRSPRING":             "wheat_hrs",
    "WHEAT":                      "wheat_srw",       # generic fallback
    "CORN":                       "corn",
    "SOYBEAN OIL":                "soybean_oil",
    "SOYBEAN MEAL":               "soybean_meal",
    "SOYBEANS":                   "soybeans",
    "SOYBEAN":                    "soybeans",        # singular safety net
    "OATS":                       "oats",
    "ROUGH RICE":                 "rough_rice",

    # ── Softs ───────────────────────────────────────────────────────────────
    "SUGAR NO. 11":               "sugar",
    "SUGAR":                      "sugar",
    "COFFEE C":                   "coffee",
    "COFFEE":                     "coffee",
    "COCOA":                      "cocoa",
    "COTTON NO. 2":               "cotton",
    "COTTON":                     "cotton",
    "FRZN CONCENTRATED ORANGE":   "orange_juice",
    "ORANGE JUICE":               "orange_juice",

    # ── Livestock ───────────────────────────────────────────────────────────
    "LIVE CATTLE":                "live_cattle",
    "FEEDER CATTLE":              "feeder_cattle",
    "LEAN HOGS":                  "lean_hogs",

    # ── Other ───────────────────────────────────────────────────────────────
    "LUMBER":                     "lumber",
    "MILK":                       "milk_cl3",
}

CFTC_DISAGG_URL = "https://www.cftc.gov/dea/newcot/f_disagg.txt"

# Confirmed positional column indices from live file (no header row)
COL_MARKET   = 0
COL_DATE     = 2
COL_OI       = 7
COL_CM_LONG  = 8
COL_CM_SHORT = 9
COL_MM_LONG  = 13
COL_MM_SHORT = 14


class CFTCSource(BaseSource):
    name = "cftc"

    def __init__(self, url: str = CFTC_DISAGG_URL):
        self.url = url

    def fetch(self) -> list[RawSignal]:
        resp = requests.get(self.url, timeout=30)
        resp.raise_for_status()

        # No header row — read purely positional
        df = pd.read_csv(
            io.StringIO(resp.text),
            header=None,
            low_memory=False,
        )

        signals = []
        for _, row in df.iterrows():
            market_name = str(row.iloc[COL_MARKET]).upper().strip()
            commodity = self._match_commodity(market_name)
            if commodity is None:
                continue

            # Parse report date
            try:
                ts = datetime.strptime(
                    str(row.iloc[COL_DATE]).strip(), "%Y-%m-%d"
                ).replace(tzinfo=timezone.utc)
            except ValueError:
                ts = datetime.now(timezone.utc)

            mm_long  = self._safe_int(row.iloc[COL_MM_LONG])
            mm_short = self._safe_int(row.iloc[COL_MM_SHORT])
            mm_net   = (mm_long - mm_short) if (mm_long is not None and mm_short is not None) else None

            signals.append(
                RawSignal(
                    source=self.name,
                    commodity=commodity,
                    timestamp=ts,
                    signal_type="positioning",
                    payload={
                        "market_name": market_name,
                        "managed_money_long":  mm_long,
                        "managed_money_short": mm_short,
                        "managed_money_net":   mm_net,
                        "commercial_long":     self._safe_int(row.iloc[COL_CM_LONG]),
                        "commercial_short":    self._safe_int(row.iloc[COL_CM_SHORT]),
                        "open_interest":       self._safe_int(row.iloc[COL_OI]),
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
            return int(str(val).strip().replace(",", ""))
        except (ValueError, TypeError):
            return None