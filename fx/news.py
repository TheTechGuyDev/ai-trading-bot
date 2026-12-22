"""Layer B: post-news exhaustion reversion, and the red-folder calendar.

Backtest calendar: high-impact USD releases (NFP, CPI, GDP at 08:30 New York; rate decisions
at 14:00 New York) detected from price at those scheduled minutes only. A historical calendar
feed is not reachable from this environment; live trading plugs in a real calendar via
`Calendar(events=[...])` with the same interface."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .structure import pip_size


class Calendar:
    def __init__(self, events: list[pd.Timestamp]):
        self.events = pd.DatetimeIndex(sorted(events))

    @classmethod
    def detect_from_prices(cls, m1: pd.DataFrame, cfg: dict) -> "Calendar":
        b = cfg["layer_b"]
        pip = pip_size(b["detect_symbol"])
        ny = m1.index.tz_convert(cfg["server_time"]["anchor_tz"])
        hm = ny.strftime("%H:%M")
        rng = (m1.high - m1.low)
        med = rng.rolling(60, min_periods=30).median().shift(1)
        is_slot = np.isin(hm, b["release_times_ny"]) & (ny.weekday < 5)
        hit = is_slot & (rng >= b["detect_range_x"] * med).to_numpy() & (rng >= b["detect_min_pips"] * pip).to_numpy()
        return cls(list(m1.index[hit]))

    @classmethod
    def from_forexfactory(cls, cfg: dict, session=None) -> "Calendar":
        """LIVE calendar: high-impact events from the Forex Factory weekly JSON (times in UTC)."""
        import requests
        c = cfg["calendar"]
        rows = (session or requests).get(c["live_url"], timeout=20, headers={"User-Agent": "Mozilla/5.0"}).json()
        ev = [pd.Timestamp(r["date"]).tz_convert("UTC") for r in rows
              if r.get("impact") == "High" and any(t in r.get("title", "") for t in c["live_titles"])]
        return cls(ev)

    def inside(self, t0, t1) -> bool:
        i = self.events.searchsorted(t0)
        return i < len(self.events) and self.events[i] <= t1

    def last_before(self, t):
        i = self.events.searchsorted(t, side="right")
        return self.events[i - 1] if i else None


def detect(symbol: str, m1: pd.DataFrame, cal: Calendar, cfg: dict) -> list[dict]:
    b = cfg["layer_b"]
    if not b["enabled"] or (b["usd_pairs_only"] and "USD" not in symbol):
        return []
    pip = pip_size(symbol)
    idx = m1.index
    hi, lo, op, cl, vol = (m1[k].to_numpy() for k in ("high", "low", "open", "close", "volume"))
    out = []
    for ev in cal.events:
        i0 = idx.searchsorted(ev)
        if i0 >= len(idx) or idx[i0] != ev:
            continue
        pre = op[i0]
        for m in range(b["entry_from_min"], b["entry_to_min"] + 1):
            k = i0 + m                     # decision at the close of minute k
            if k >= len(idx):
                break
            seg_h, seg_l = hi[i0:k + 1], lo[i0:k + 1]
            up = seg_h.max() - pre >= pre - seg_l.min()
            side = -1 if up else 1         # fade the spike
            ext_before = (hi[i0:k - b["stall_bars"] + 1].max() if up else lo[i0:k - b["stall_bars"] + 1].min())
            last = slice(k - b["stall_bars"] + 1, k + 1)
            stalled = (hi[last] < ext_before).all() if up else (lo[last] > ext_before).all()
            spike_vol = vol[i0:i0 + b["spike_volume_bars"]].mean()
            if not stalled or vol[last].mean() >= b["volume_decline_x"] * spike_vol:
                continue
            out.append({"layer": "B", "symbol": symbol, "time": idx[k] + pd.Timedelta(minutes=1), "release": ev,
                        "side": side, "sweep_extreme": ext_before, "spike_origin": pre,
                        "stop_buffer": b["stop_buffer_pips"] * pip, "status": "candidate"})
            break
    return out
