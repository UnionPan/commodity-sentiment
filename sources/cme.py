"""
sources/cme.py — CME/futures market data via yfinance (free fallback).

Uses yfinance to pull front-month futures prices and compute derived
signals: put/call ratio proxy via implied vol (via options chain),
and basic momentum. No API key needed for yfinance.

Tickers follow Yahoo Finance conventions for futures:
  CL=F  → WTI Crude Oil
  GC=F  → Gold
  SI=F  → Silver
  HG=F  → Copper
  NG=F  → Natural Gas
  ZC=F  → Corn
  ZW=F  → Wheat
  ZS=F  → Soybeans
"""

from datetime import datetime, timezone

import yfinance as yf

from .base import BaseSource, RawSignal

FUTURES_MAP: dict[str, str] = {
    "CL=F": "crude_oil",
    "GC=F": "gold",
    "SI=F": "silver",
    "HG=F": "copper",
    "NG=F": "natural_gas",
    "ZC=F": "corn",
    "ZW=F": "wheat",
    "ZS=F": "soybeans",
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
