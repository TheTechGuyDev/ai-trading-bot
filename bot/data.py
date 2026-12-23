"""Market data: download hourly candles from Coinbase's public API and cache them.

Coinbase is used because Bybit blocks US servers (this dev machine and GitHub
Actions both run in the US). Major-coin prices differ by well under 0.1%
between big exchanges, so the signals are the same.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

BASE = "https://api.exchange.coinbase.com"
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
MAX_CANDLES = 300  # Coinbase limit per request
HEADERS = {"User-Agent": "tradebot/0.1"}


def _get(url: str, params: dict, retries: int = 5):
    for attempt in range(retries):
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=20)
            if r.status_code == 429:
                time.sleep(1 + attempt)
                continue
            r.raise_for_status()
            return r.json()
        except requests.RequestException:
            if attempt == retries - 1:
                raise
            time.sleep(1 + 2 * attempt)
    raise RuntimeError("unreachable")


def fetch_candles(symbol: str, start: datetime, end: datetime, granularity: int = 3600) -> pd.DataFrame:
    """Fetch candles in [start, end). Returns DataFrame indexed by UTC open time."""
    rows = []
    step = granularity * MAX_CANDLES
    t0 = int(start.timestamp())
    t_end = int(end.timestamp())
    while t0 < t_end:
        t1 = min(t0 + step, t_end)
        data = _get(
            f"{BASE}/products/{symbol}/candles",
            {
                "granularity": granularity,
                "start": datetime.fromtimestamp(t0, timezone.utc).isoformat(),
                "end": datetime.fromtimestamp(t1, timezone.utc).isoformat(),
            },
        )
        rows.extend(data)
        t0 = t1
        time.sleep(0.12)
    if not rows:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    df = pd.DataFrame(rows, columns=["time", "low", "high", "open", "close", "volume"])
    df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
    df = df.drop_duplicates("time").set_index("time").sort_index()
    df = df[["open", "high", "low", "close", "volume"]].astype(float)
    return df


def drop_unclosed(df: pd.DataFrame, granularity: int = 3600, now: datetime | None = None) -> pd.DataFrame:
    """Remove the candle that is still forming (its close time is in the future)."""
    now = now or datetime.now(timezone.utc)
    close_times = df.index + pd.Timedelta(seconds=granularity)
    return df[close_times <= now]


def resample(df: pd.DataFrame, hours: int) -> pd.DataFrame:
    """Build N-hour candles from hourly ones. Only complete candles are kept."""
    if hours == 1:
        return df
    rule = f"{hours}h"
    g = df.resample(rule, label="left", closed="left", origin="epoch")
    out = g.agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    out = out[g.size() == hours]
    return out.dropna()


def load_history(symbol: str, start: str = "2023-01-01", granularity: int = 3600, refresh: bool = True) -> pd.DataFrame:
    """Load cached history, topping it up with anything new."""
    DATA_DIR.mkdir(exist_ok=True)
    path = DATA_DIR / f"{symbol}_{granularity}.parquet"
    start_dt = pd.Timestamp(start, tz="UTC").to_pydatetime()
    now = datetime.now(timezone.utc)
    if path.exists():
        df = pd.read_parquet(path)
        if refresh:
            last = df.index[-1].to_pydatetime()
            new = fetch_candles(symbol, last, now, granularity)
            df = pd.concat([df, new])
            df = df[~df.index.duplicated(keep="last")].sort_index()
    else:
        df = fetch_candles(symbol, start_dt, now, granularity)
    df = drop_unclosed(df, granularity, now)
    df.to_parquet(path)
    return df[df.index >= pd.Timestamp(start, tz="UTC")]


def check_quality(df: pd.DataFrame, granularity: int = 3600) -> dict:
    gaps = df.index.to_series().diff().dt.total_seconds().fillna(granularity)
    return {
        "rows": len(df),
        "first": str(df.index[0]),
        "last": str(df.index[-1]),
        "missing_bars": int(((gaps / granularity) - 1).clip(lower=0).sum()),
        "largest_gap_hours": float(gaps.max() / 3600),
        "bad_ohlc": int(((df.high < df[["open", "close"]].max(axis=1)) | (df.low > df[["open", "close"]].min(axis=1))).sum()),
    }


if __name__ == "__main__":
    import json
    import sys

    cfg = json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text())
    start = sys.argv[1] if len(sys.argv) > 1 else "2023-01-01"
    for s in cfg["symbols"]:
        df = load_history(s, start)
        print(s, check_quality(df))
