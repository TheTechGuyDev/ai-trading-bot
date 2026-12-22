"""Technical indicators. Every value at row t uses only data up to and including t."""
from __future__ import annotations

import numpy as np
import pandas as pd


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def wilder(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1 / n, adjust=False).mean()


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    prev = df.close.shift(1)
    tr = pd.concat([df.high - df.low, (df.high - prev).abs(), (df.low - prev).abs()], axis=1).max(axis=1)
    return wilder(tr, n)


def rsi(s: pd.Series, n: int = 14) -> pd.Series:
    d = s.diff()
    up = wilder(d.clip(lower=0), n)
    dn = wilder((-d).clip(lower=0), n)
    rs = up / dn.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50)


def adx(df: pd.DataFrame, n: int = 14) -> pd.Series:
    up = df.high.diff()
    dn = -df.low.diff()
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    a = atr(df, n)
    plus_di = 100 * wilder(pd.Series(plus_dm, index=df.index), n) / a
    minus_di = 100 * wilder(pd.Series(minus_dm, index=df.index), n) / a
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    return wilder(dx.fillna(0), n)


def add_all(df: pd.DataFrame, bars_per_day: int = 24) -> pd.DataFrame:
    """Add the indicator columns every strategy and the ML filter use."""
    df = df.copy()
    c = df.close
    df["ema20"], df["ema50"], df["ema200"] = ema(c, 20), ema(c, 50), ema(c, 200)
    df["atr"] = atr(df, 14)
    df["atr_pct"] = df.atr / c
    df["rsi"] = rsi(c, 14)
    df["adx"] = adx(df, 14)
    mid = c.rolling(20).mean()
    sd = c.rolling(20).std()
    df["bb_mid"], df["bb_up"], df["bb_lo"] = mid, mid + 2 * sd, mid - 2 * sd
    df["bb_width"] = (df.bb_up - df.bb_lo) / mid
    df["dc_high55"] = df.high.rolling(55).max().shift(1)
    df["dc_low20"] = df.low.rolling(20).min().shift(1)
    df["dc_low55"] = df.low.rolling(55).min().shift(1)
    df["dc_high20"] = df.high.rolling(20).max().shift(1)
    df["vol_ratio"] = df.volume / df.volume.rolling(20).mean()
    df["sma_trend"] = c.rolling(50 * bars_per_day).mean()  # 50-day trend; SMA so live and backtest values match exactly
    for n in (1, 6, 24, 72):
        df[f"ret_{n}"] = c.pct_change(max(1, n * bars_per_day // 24))
    df["vola_24"] = c.pct_change().rolling(bars_per_day).std()
    df["vola_ratio"] = df.vola_24 / c.pct_change().rolling(bars_per_day * 14).std()
    df["dist_ema200"] = c / df.ema200 - 1
    df["hour"] = df.index.hour
    df["dow"] = df.index.dayofweek
    return df
