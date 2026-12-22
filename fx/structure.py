"""Allowed indicators only: ATR(14), volume, and price structure (levels, H1 bias, order blocks)."""
from __future__ import annotations

import numpy as np
import pandas as pd


def pip_size(symbol: str) -> float:
    return 0.01 if symbol.endswith("JPY") else 0.0001


def atr(df: pd.DataFrame, period: int) -> pd.Series:
    prev = df.close.shift(1)
    tr = pd.concat([df.high - df.low, (df.high - prev).abs(), (df.low - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / period, adjust=False).mean()


def add_atr(df: pd.DataFrame, period: int, mean_period: int, prefix: str = "") -> pd.DataFrame:
    df[prefix + "atr"] = atr(df, period)
    df[prefix + "atr_ratio"] = df[prefix + "atr"] / df[prefix + "atr"].rolling(mean_period).mean()
    return df


def h1_bias(h1: pd.DataFrame, n: int) -> pd.Series:
    """+1 bullish structure (higher high AND higher low over the last n completed H1 bars
    vs the n before), -1 bearish (lower high AND lower low), 0 otherwise.
    Indexed by the time the bias becomes known (end of the last completed H1 bar)."""
    hh = h1.high.rolling(n).max()
    ll = h1.low.rolling(n).min()
    bull = (hh > hh.shift(n)) & (ll > ll.shift(n))
    bear = (hh < hh.shift(n)) & (ll < ll.shift(n))
    b = pd.Series(np.where(bull, 1, np.where(bear, -1, 0)), index=h1.index + pd.Timedelta(hours=1))
    return b


def order_blocks(m15: pd.DataFrame, min_body: float) -> list[dict]:
    """Order block = last opposite-coloured M15 candle before a displacement candle (body >=
    min_body of range) that closes beyond that candle. Bearish OB (resistance) from an up
    candle followed by a bearish displacement; bullish OB the mirror. 'known' = time it is
    confirmed (close of the displacement candle)."""
    o, h, l, c = (m15[k].to_numpy() for k in ("open", "high", "low", "close"))
    rng = np.maximum(h - l, 1e-12)
    body = np.abs(c - o) / rng
    out = []
    for i in range(1, len(m15)):
        if body[i] < min_body:
            continue
        if c[i] < o[i] and c[i - 1] > o[i - 1] and c[i] < l[i - 1]:
            out.append({"side": -1, "lo": l[i - 1], "hi": h[i - 1], "known": m15.index[i] + pd.Timedelta(minutes=15), "i": i})
        elif c[i] > o[i] and c[i - 1] < o[i - 1] and c[i] > h[i - 1]:
            out.append({"side": 1, "lo": l[i - 1], "hi": h[i - 1], "known": m15.index[i] + pd.Timedelta(minutes=15), "i": i})
    return out


def fresh_ob_near(obs: list[dict], m15: pd.DataFrame, t, side: int, price: float, max_dist: float,
                  max_age: pd.Timedelta) -> bool:
    """Is there an unmitigated order block for a trade of direction `side` (-1 short needs a
    bearish OB above price, +1 long a bullish OB below) within max_dist of price, known by t,
    no older than max_age, and not traded back into since it was confirmed (before t)?"""
    hi_arr, lo_arr, idx = m15.high.to_numpy(), m15.low.to_numpy(), m15.index
    for ob in reversed(obs):
        if ob["known"] > t:
            continue
        if t - ob["known"] > max_age:
            break
        if ob["side"] != side:
            continue
        dist = ob["lo"] - price if side == -1 else price - ob["hi"]
        if dist < -max_dist or dist > max_dist:
            continue
        j0 = ob["i"] + 1
        j1 = idx.searchsorted(t - pd.Timedelta(minutes=15), side="right")
        seg_hi, seg_lo = hi_arr[j0:j1], lo_arr[j0:j1]
        mitigated = (seg_hi >= ob["lo"]).any() if side == -1 else (seg_lo <= ob["hi"]).any()
        if not mitigated:
            return True
    return False
