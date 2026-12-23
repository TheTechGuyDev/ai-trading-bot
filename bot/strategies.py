"""Trading strategies (spot, long-only).

Each strategy adds two boolean columns to the indicator frame:
  <name>_entry : buy at the NEXT bar's open
  <name>_exit  : sell at the NEXT bar's open
and declares its stop rules in ATR multiples. Signals use closed bars only.

Market regime decides which strategy may act:
  trend_up   : price above EMA200 and the 50-day trend, ADX strong
  range      : weak ADX
  downtrend  : price below the 50-day trend -> no new longs (capital protection)
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class Strategy:
    name: str
    stop_atr: float      # initial stop distance below entry, in ATRs
    trail_atr: float     # trailing stop distance below highest high, in ATRs (0 = off)
    max_bars: int        # time stop in bars (0 = off)
    take_profit_atr: float = 0.0  # 0 = off
    side: str = "long"            # "long" (buy first) or "short" (sell first, perpetual futures)


TREND = Strategy("trend", stop_atr=2.5, trail_atr=3.5, max_bars=0)
BREAKOUT = Strategy("breakout", stop_atr=2.0, trail_atr=3.0, max_bars=0)
MEANREV = Strategy("meanrev", stop_atr=2.0, trail_atr=0.0, max_bars=36, take_profit_atr=3.0)

# Short side (perpetual futures): mirror images of the long strategies
TREND_SHORT = Strategy("trend_short", stop_atr=2.5, trail_atr=3.5, max_bars=0, side="short")
BREAKDOWN = Strategy("breakdown", stop_atr=2.0, trail_atr=3.0, max_bars=0, side="short")

ALL = [TREND, BREAKOUT, MEANREV, TREND_SHORT, BREAKDOWN]  # priority order
BY_NAME = {s.name: s for s in ALL}


def regime(df: pd.DataFrame) -> pd.Series:
    r = pd.Series("range", index=df.index)
    up = (df.close > df.ema200) & (df.close > df.sma_trend) & (df.adx > 22)
    down = df.close < df.sma_trend
    r[up] = "trend_up"
    r[down] = "downtrend"
    return r


def add_signals(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["regime"] = regime(df)
    above_long = df.close > df.sma_trend

    # 1) Trend following: fast EMA crosses above slow EMA inside an uptrend
    cross_up = (df.ema20 > df.ema50) & (df.ema20.shift(1) <= df.ema50.shift(1))
    df["trend_entry"] = cross_up & (df.regime == "trend_up")
    df["trend_exit"] = df.ema20 < df.ema50

    # 2) Breakout: new 55-bar high on strong volume, while the long trend is up
    df["breakout_entry"] = (
        (df.close > df.dc_high55) & (df.vol_ratio > 1.5) & above_long & (df.close > df.ema200)
    )
    df["breakout_exit"] = df.close < df.dc_low20

    # 3) Mean reversion: oversold dip in a calm market that is not in a downtrend
    df["meanrev_entry"] = (
        (df.regime == "range") & above_long & (df.rsi < 28) & (df.close < df.bb_lo)
    )
    df["meanrev_exit"] = (df.close > df.bb_mid) | (df.rsi > 60)

    # 4) Trend short: fast EMA crosses below slow EMA inside a confirmed downtrend
    below_long = df.close < df.sma_trend
    strong_down = below_long & (df.close < df.ema200) & (df.adx > 22)
    cross_dn = (df.ema20 < df.ema50) & (df.ema20.shift(1) >= df.ema50.shift(1))
    df["trend_short_entry"] = cross_dn & strong_down
    df["trend_short_exit"] = df.ema20 > df.ema50

    # 5) Breakdown: new 55-bar low on strong volume, while the long trend is down
    df["breakdown_entry"] = (df.close < df.dc_low55) & (df.vol_ratio > 1.5) & below_long & (df.close < df.ema200)
    df["breakdown_exit"] = df.close > df.dc_high20

    warm = df.sma_trend.notna()
    for s in ALL:
        df[f"{s.name}_entry"] &= warm
    return df
