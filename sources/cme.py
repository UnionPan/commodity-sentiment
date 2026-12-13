"""
sources/cme.py — CME/futures market data via yfinance (free fallback).

Uses yfinance to pull front-month futures prices and compute derived
signals: put/call ratio proxy via implied vol (via options chain),
and basic momentum. No API key needed for yfinance.

Yahoo continuous-front-month futures conventions:
  Energy   : CL=F (WTI), BZ=F (Brent), NG=F (NatGas), HO=F (Heat Oil), RB=F (RBOB)
  Metals   : GC=F (Gold), SI=F (Silver), HG=F (Copper), PL=F (Platinum), PA=F (Palladium)
  Grains   : ZC=F (Corn), ZW=F (Wheat-SRW), KE=F (Wheat-HRW), MWE=F (Wheat-HRS),
             ZS=F (Soybeans), ZL=F (Soy Oil), ZM=F (Soy Meal), ZO=F (Oats), ZR=F (Rice)
  Softs    : SB=F (Sugar), KC=F (Coffee), CC=F (Cocoa), CT=F (Cotton), OJ=F (FCOJ)
  Live     : LE=F (Live Cattle), GF=F (Feeder Cattle), HE=F (Lean Hogs)
  Other    : LBR=F (Lumber)

Commodity slugs MUST line up with the names emitted by sources/cftc.py so the
aggregator joins them correctly.
"""

from datetime import datetime, timezone

import yfinance as yf

from .base import BaseSource, RawSignal

FUTURES_MAP: dict[str, str] = {
    # Energy
    "CL=F":  "crude_oil_wti",
    "BZ=F":  "crude_oil_brent",
    "NG=F":  "natural_gas",
    "HO=F":  "heating_oil",
    "RB=F":  "rbob_gasoline",

    # Metals
    "GC=F":  "gold",
    "SI=F":  "silver",
    "HG=F":  "copper",
    "PL=F":  "platinum",
    "PA=F":  "palladium",

    # Grains
    "ZC=F":  "corn",
    "ZW=F":  "wheat_srw",
    "KE=F":  "wheat_hrw",
    "MWE=F": "wheat_hrs",
    "ZS=F":  "soybeans",
    "ZL=F":  "soybean_oil",
    "ZM=F":  "soybean_meal",
    "ZO=F":  "oats",
    "ZR=F":  "rough_rice",

    # Softs
    "SB=F":  "sugar",
    "KC=F":  "coffee",
    "CC=F":  "cocoa",
    "CT=F":  "cotton",
    "OJ=F":  "orange_juice",

    # Livestock
    "LE=F":  "live_cattle",
    "GF=F":  "feeder_cattle",
    "HE=F":  "lean_hogs",

    # Other
    "LBR=F": "lumber",
}


class CMESource(BaseSource):
    name = "cme_futures"

    def __init__(
        self,
        tickers: dict[str, str] = FUTURES_MAP,
        lookback_days: int = 5,
    ):
        self.tickers = tickers
        self.lookback_days = lookback_days

    def fetch(self) -> list[RawSignal]:
        signals = []
        for ticker, commodity in self.tickers.items():
            try:
                signal = self._fetch_ticker(ticker, commodity)
                if signal:
                    signals.append(signal)
            except Exception as exc:
                from config import get_logger
                get_logger(self.name).warning(
                    f"Ticker {ticker} failed: {exc}"
                )
        return signals

    def _fetch_ticker(self, ticker: str, commodity: str) -> RawSignal | None:
        t = yf.Ticker(ticker)
        hist = t.history(period=f"{self.lookback_days}d", interval="1d")

        if hist.empty:
            return None

        latest = hist.iloc[-1]
        prev = hist.iloc[-2] if len(hist) > 1 else hist.iloc[-1]

        price = float(latest["Close"])
        prev_price = float(prev["Close"])
        pct_change = (price - prev_price) / prev_price if prev_price else 0.0
        volume = float(latest.get("Volume", 0))

        # Momentum signal: simple 5-day return direction
        first_price = float(hist.iloc[0]["Close"])
        momentum_5d = (price - first_price) / first_price if first_price else 0.0

        # Try to get options data for implied vol proxy (may not exist for all futures)
        iv_atm = self._get_iv_proxy(t)

        ts = datetime.now(timezone.utc)

        return RawSignal(
            source=self.name,
            commodity=commodity,
            timestamp=ts,
            signal_type="price",
            payload={
                "ticker": ticker,
                "price": price,
                "pct_change_1d": round(pct_change, 6),
                "momentum_5d": round(momentum_5d, 6),
                "volume": volume,
                "iv_atm_proxy": iv_atm,
            },
            tags=["futures", "price", "momentum"],
        )

    @staticmethod
    def _get_iv_proxy(ticker_obj: yf.Ticker) -> float | None:
        """
        Attempt to get ATM implied vol from the nearest expiry options chain.
        Returns None if options data is unavailable (common for futures tickers).
        """
        try:
            expirations = ticker_obj.options
            if not expirations:
                return None
            chain = ticker_obj.option_chain(expirations[0])
            calls = chain.calls
            if calls.empty or "impliedVolatility" not in calls.columns:
                return None
            # Rough ATM proxy: median IV across all strikes
            iv = float(calls["impliedVolatility"].median())
            return round(iv, 4)
        except Exception:
            return None
