"""Data feed: Dukascopy 1-minute bid/ask candles, cached per day.

File format (LZMA, big-endian, 24 bytes per row): seconds-from-midnight UTC,
open, close, low, high (int, price * point_scale), tick volume (float).
"""
from __future__ import annotations

import lzma
import struct
import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import requests

CACHE = Path(__file__).resolve().parent / "data_cache"
URL = "https://datafeed.dukascopy.com/datafeed/{sym}/{y}/{m:02d}/{d:02d}/{side}_candles_min_1.bi5"
HEADERS = {"User-Agent": "Mozilla/5.0"}


from .instruments import point_scale, spec  # noqa: E402


def _fetch(symbol: str, day: date, side: str, session: requests.Session) -> bytes | None:
    """File bytes, b"" if the day has no file, None if the feed refused (retry later)."""
    url = URL.format(sym=symbol, y=day.year, m=day.month - 1, d=day.day, side=side)  # month is 0-based
    for attempt in range(3):
        try:
            r = session.get(url, headers=HEADERS, timeout=30)
            if r.status_code == 200:
                return r.content
            if r.status_code == 404:
                return b""
        except requests.RequestException:
            pass
        time.sleep(5 * (attempt + 1))
    return None


def _decode(blob: bytes, day: date, scale: int, prefix: str) -> pd.DataFrame:
    if not blob:
        return pd.DataFrame()
    raw = lzma.decompress(blob)
    rows = [struct.unpack(">5if", raw[i:i + 24]) for i in range(0, len(raw), 24)]
    a = np.array(rows, dtype=float)
    idx = pd.Timestamp(day, tz="UTC") + pd.to_timedelta(a[:, 0], unit="s")
    df = pd.DataFrame({f"{prefix}open": a[:, 1] / scale, f"{prefix}close": a[:, 2] / scale,
                       f"{prefix}low": a[:, 3] / scale, f"{prefix}high": a[:, 4] / scale}, index=idx)
    if prefix == "":
        df["volume"] = a[:, 5]
    return df


def day_m1(symbol: str, day: date, session: requests.Session | None = None) -> pd.DataFrame:
    """Bid OHLCV + ask OHLC for one UTC day. Cached; flat (no-trade) minutes dropped."""
    path = CACHE / symbol / f"{day:%Y-%m-%d}.parquet"
    if path.exists():
        return pd.read_parquet(path)
    session = session or requests.Session()
    scale = point_scale(symbol)
    b_raw = _fetch(symbol, day, "BID", session)
    a_raw = _fetch(symbol, day, "ASK", session) if b_raw is not None else None
    if b_raw is None or a_raw is None:
        return None                      # not cached: a later pass retries this day
    bid = _decode(b_raw, day, scale, "")
    lo_hi = spec(symbol).get("price_range")
    if lo_hi and len(bid) and not (lo_hi[0] <= float(bid.close.median()) <= lo_hi[1]):
        raise SystemExit(f"{symbol} {day}: price {bid.close.median()} outside {lo_hi}: wrong price scale, refusing to cache")
    ask = _decode(a_raw, day, scale, "ask_")
    df = bid.join(ask, how="inner") if len(bid) and len(ask) else pd.DataFrame()
    if len(df):
        df = df[df.volume > 0]
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path)
    return df


def load_m1(symbol: str, start: str, end: str, pause: float | None = None) -> pd.DataFrame:
    """All M1 candles in [start, end) (UTC dates). Saturdays are skipped (market closed)."""
    import os
    pause = float(os.environ.get("FX_DL_PAUSE", "1.5")) if pause is None else pause
    s = requests.Session()
    days, d, stop = [], pd.Timestamp(start).date(), pd.Timestamp(end).date()
    while d < stop:
        if d.weekday() != 5:
            cached = (CACHE / symbol / f"{d:%Y-%m-%d}.parquet").exists()
            x = day_m1(symbol, d, s)
            if x is not None:
                days.append(x)
            if not cached:
                time.sleep(pause if x is not None else 30)
        d += timedelta(days=1)
    days = [x for x in days if x is not None and len(x)]
    return pd.concat(days).sort_index() if days else pd.DataFrame()


def resample(m1: pd.DataFrame, minutes: int) -> pd.DataFrame:
    rule = f"{minutes}min"
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum",
           "ask_close": "last"}
    out = m1.resample(rule, label="left", closed="left").agg(agg).dropna(subset=["open"])
    out["spread"] = out.ask_close - out.close
    return out


def missing_days(symbol: str, start: str, end: str) -> int:
    d, stop, n = pd.Timestamp(start).date(), pd.Timestamp(end).date(), 0
    while d < stop:
        n += d.weekday() != 5 and not (CACHE / symbol / f"{d:%Y-%m-%d}.parquet").exists()
        d += timedelta(days=1)
    return n


if __name__ == "__main__":
    import sys
    syms, start, end = sys.argv[1].split(","), sys.argv[2], sys.argv[3]
    deadline = time.time() + float(sys.argv[4]) * 60 if len(sys.argv) > 4 else None
    for rnd in range(30):                     # keep passing until every day is cached
        left = {s: missing_days(s, start, end) for s in syms}
        print(f"pass {rnd}: missing {left}", flush=True)
        if not any(left.values()) or (deadline and time.time() > deadline):
            break
        for sym in syms:
            if left[sym]:
                load_m1(sym, start, end)
    left = {s: missing_days(s, start, end) for s in syms}
    if any(left.values()):
        print(f"INCOMPLETE: missing days {left}. Re-run the workflow: cached days are kept.", flush=True)
        sys.exit(2)
    print("COMPLETE", flush=True)
