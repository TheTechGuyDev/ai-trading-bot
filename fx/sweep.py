"""Layer A: liquidity sweep reversal detector (M5 signals, M15/H1 context).

Produces candidate setups. It does not decide sizing, slots or aborts: that is done by the
engine, so every decision can be logged in one place."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .structure import fresh_ob_near, pip_size


def session_levels(m5: pd.DataFrame, sv: pd.DatetimeIndex, lon_open: int = 7 * 60, ny_open: int = 13 * 60 + 30) -> pd.DataFrame:
    """Per M5 bar, the liquidity levels known at that bar (server-time based):
    prior day high/low, today's Asian range (00:00-London open) once complete, the previous
    session range (London open-NY open today for NY; prior day NY open-24:00 for London)."""
    day = sv.normalize()
    mod = sv.hour * 60 + sv.minute
    df = pd.DataFrame({"high": m5.high.to_numpy(), "low": m5.low.to_numpy(), "day": day, "mod": mod}, index=m5.index)
    daily = df.groupby("day").agg(dh=("high", "max"), dl=("low", "min"))
    prev = daily.shift(1)
    asia = df[df["mod"] < lon_open].groupby("day").agg(ah=("high", "max"), al=("low", "min"))
    lon = df[(df["mod"] >= lon_open) & (df["mod"] < ny_open)].groupby("day").agg(lh=("high", "max"), ll=("low", "min"))
    nyp = df[df["mod"] >= ny_open].groupby("day").agg(nh=("high", "max"), nl=("low", "min")).shift(1, freq="D")
    out = pd.DataFrame(index=m5.index)
    out["pdh"] = prev.dh.reindex(day).to_numpy()
    out["pdl"] = prev.dl.reindex(day).to_numpy()
    after_asia = mod >= lon_open
    out["ah"] = np.where(after_asia, asia.ah.reindex(day).to_numpy(), np.nan)
    out["al"] = np.where(after_asia, asia.al.reindex(day).to_numpy(), np.nan)
    after_lon = mod >= ny_open
    out["sh"] = np.where(after_lon, lon.lh.reindex(day).to_numpy(), nyp.nh.reindex(day).to_numpy())
    out["sl"] = np.where(after_lon, lon.ll.reindex(day).to_numpy(), nyp.nl.reindex(day).to_numpy())
    return out


HIGH_LEVELS, LOW_LEVELS = ("pdh", "ah", "sh"), ("pdl", "al", "sl")


def _touches(highs: np.ndarray, level: float, tol: float, gap: int) -> int:
    near = np.flatnonzero(np.abs(highs - level) <= tol)
    if len(near) == 0:
        return 0
    return 1 + int((np.diff(near) >= gap).sum())


def detect(symbol: str, m5: pd.DataFrame, sv: pd.DatetimeIndex, m15: pd.DataFrame, obs: list, h1b: pd.Series,
           clock, cfg: dict, scan_from: int = 0) -> list[dict]:
    """scan_from: first sweep-bar index to scan (live runner scans only the newest bars).
    A setup is reported as soon as its displacement candle has closed, so a live runner
    that sees only completed bars finds exactly the same setups at the same times."""
    a = cfg["layer_a"]
    pip = pip_size(symbol)
    lv = session_levels(m5, sv, clock.windows["london"][0], clock.windows["ny"][0])
    o, h, l, c = (m5[k].to_numpy() for k in ("open", "high", "low", "close"))
    times = m5.index
    lb = int(a["touch_lookback_hours"] * 12)
    tol, gap = a["touch_tolerance_pips"] * pip, a["touch_min_gap_bars"]
    smin, smax = a["sweep_min_pips"] * pip, a["sweep_max_pips"] * pip
    bias = h1b.reindex(times, method="ffill").fillna(0).to_numpy()
    cands = []
    n = len(m5)
    for i in range(max(lb, scan_from), n - 1):
        win = clock.window_of(sv[i], for_entry=False)
        if win is None or sv[i].weekday() >= 5:
            continue
        for side, names in ((-1, HIGH_LEVELS), (1, LOW_LEVELS)):
            for name in names:
                L = lv[name].iat[i]
                if not np.isfinite(L):
                    continue
                if side == -1:
                    ex = h[i] - L
                    if not (smin <= ex <= smax and c[i] < L):
                        continue
                    past = h[i - lb:i]
                else:
                    ex = L - l[i]
                    if not (smin <= ex <= smax and c[i] > L):
                        continue
                    past = l[i - lb:i]
                if _touches(past, L, tol, gap) < a["min_touches"]:
                    continue
                fresh_level = not ((past - L >= smin).any() if side == -1 else (L - past >= smin).any())
                # displacement within the next N bars
                for j in range(i + 1, min(i + 1 + a["displacement_max_bars"], n)):
                    rng = h[j] - l[j]
                    if rng <= 0 or abs(c[j] - o[j]) / rng < a["displacement_min_body"]:
                        continue
                    if (side == -1 and c[j] < o[j]) or (side == 1 and c[j] > o[j]):
                        break
                else:
                    continue
                extreme = h[i:j + 1].max() if side == -1 else l[i:j + 1].min()
                limit = l[j] + a["limit_retrace"] * rng
                armed = times[j] + pd.Timedelta(minutes=5)          # displacement candle closed
                b = int(bias[j])
                opposed = b == -side
                ob = fresh_ob_near(obs, m15, armed, side, limit, a["ob_max_distance_pips"] * pip,
                                   pd.Timedelta(hours=a["ob_max_age_hours"]))
                if opposed and not ob:
                    cands.append({"layer": "A", "symbol": symbol, "time": armed, "side": side, "status": "discard",
                                  "reason": "h1_opposed_no_ob", "level": name})
                    continue
                # nearest opposing liquidity pool beyond the entry (may shorten TP2)
                pools = [lv[n].iat[j] for n in (LOW_LEVELS if side == -1 else HIGH_LEVELS)]
                pools = [p for p in pools if np.isfinite(p) and (p < limit if side == -1 else p > limit)]
                cands.append({
                    "layer": "A", "symbol": symbol, "time": armed, "sweep_time": times[i], "side": side,
                    "level": name, "level_price": L, "sweep_extreme": extreme, "limit": limit,
                    "tp1_pool": (max(pools) if side == -1 else min(pools)) if pools else None,
                    "h1_bias": b, "fresh": bool(fresh_level or ob), "window": clock.window_of(sv[i], False),
                    "valid_until": armed + pd.Timedelta(minutes=5 * a["limit_valid_bars"]),
                    "status": "candidate"})
                break  # one setup per bar and side
    return cands
