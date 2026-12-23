"""Backtester: replays history bar by bar through the same Engine the paper trader uses.

Usage:
  python -m bot.backtest                      # full period
  python -m bot.backtest 2025-01-01 2026-12-31
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from .data import load_history, resample
from .engine import Engine
from .indicators import add_all
from .strategies import ALL, add_signals

ROOT = Path(__file__).resolve().parent.parent
FEATURES = ["atr_pct", "rsi", "adx", "bb_width", "vol_ratio", "ret_1", "ret_6", "ret_24", "ret_72",
            "vola_24", "vola_ratio", "dist_ema200", "hour", "dow"]
ROW_COLS = ["open", "high", "low", "close", "atr"] + [f"{s.name}_{k}" for s in ALL for k in ("entry", "exit")]


def load_cfg() -> dict:
    return json.loads((ROOT / "config.json").read_text())


def prepare(hourly: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Hourly candles -> strategy candles (cfg bar_hours) -> indicators -> signals."""
    h = cfg["bar_hours"]
    df = add_signals(add_all(resample(hourly, h), 24 // h))
    for st in ALL:
        if st.name not in cfg["strategies"]:
            df[f"{st.name}_entry"] = False
    return df


def _ts(x) -> pd.Timestamp:
    t = pd.Timestamp(x)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def frame_rows(frames: dict[str, pd.DataFrame], start=None, end=None):
    """Yield (time_iso, {symbol: row}) in time order across all symbols."""
    per_sym = {}
    for sym, df in frames.items():
        d = df
        if start is not None:
            d = d[d.index >= _ts(start)]
        if end is not None:
            d = d[d.index < _ts(end)]
        cols = {c: d[c].to_numpy() for c in ROW_COLS}
        feats = d[FEATURES].to_numpy()
        times = d.index.strftime("%Y-%m-%dT%H:%M:%SZ")
        per_sym[sym] = {t: i for i, t in enumerate(times)}, cols, feats
    all_times = sorted(set().union(*[m.keys() for m, _, _ in per_sym.values()]))
    for t in all_times:
        bars = {}
        for sym, (idx, cols, feats) in per_sym.items():
            i = idx.get(t)
            if i is None:
                continue
            row = {c: (bool(v[i]) if v.dtype == bool else float(v[i])) for c, v in cols.items()}
            row["_features"] = dict(zip(FEATURES, map(float, feats[i])))
            bars[sym] = row
        yield t, bars


def run(frames: dict[str, pd.DataFrame], cfg: dict, start=None, end=None, ml_filter=None) -> Engine:
    eng = Engine(cfg, ml_filter=ml_filter)
    for t, bars in frame_rows(frames, start, end):
        eng.step(t, bars)
    return eng


def metrics(eng: Engine, frames: dict[str, pd.DataFrame] | None = None, start=None, end=None) -> dict:
    s = eng.s
    eq = pd.Series([e for _, e in s["equity_log"]], index=pd.to_datetime([t for t, _ in s["equity_log"]]))
    if eq.empty:
        return {}
    trades = pd.DataFrame(s["trades"])
    years = max((eq.index[-1] - eq.index[0]).total_seconds() / (365.25 * 86400), 1e-9)
    total = eq.iloc[-1] / s["starting_cash"] - 1
    daily = eq.resample("1D").last().pct_change().dropna()
    dd = (eq / eq.cummax() - 1).min()
    out = {
        "start": str(eq.index[0].date()), "end": str(eq.index[-1].date()),
        "final_equity": round(eq.iloc[-1], 2),
        "total_return_%": round(100 * total, 2),
        "cagr_%": round(100 * ((1 + total) ** (1 / years) - 1), 2),
        "max_drawdown_%": round(100 * dd, 2),
        "sharpe": round(daily.mean() / daily.std() * np.sqrt(365), 2) if daily.std() > 0 else 0.0,
        "trades": len(trades),
        "halted": s["halted"],
    }
    if len(trades):
        wins = trades[trades.pnl > 0]
        losses = trades[trades.pnl <= 0]
        out.update({
            "win_rate_%": round(100 * len(wins) / len(trades), 1),
            "profit_factor": round(wins.pnl.sum() / -losses.pnl.sum(), 2) if len(losses) and losses.pnl.sum() < 0 else float("inf"),
            "avg_win_%": round(100 * wins["return"].mean(), 2) if len(wins) else 0,
            "avg_loss_%": round(100 * losses["return"].mean(), 2) if len(losses) else 0,
            "by_strategy": {k: {"n": int(len(g)), "pnl": round(g.pnl.sum(), 2), "win_%": round(100 * (g.pnl > 0).mean(), 1)}
                            for k, g in trades.groupby("strategy")},
        })
    if frames:
        bh = []
        for df in frames.values():
            d = df.close
            if start is not None:
                d = d[d.index >= _ts(start)]
            if end is not None:
                d = d[d.index < _ts(end)]
            bh.append(d.iloc[-1] / d.iloc[0] - 1)
        bh_eq = pd.concat([df.close for df in frames.values()], axis=1).ffill()
        if start is not None:
            bh_eq = bh_eq[bh_eq.index >= _ts(start)]
        if end is not None:
            bh_eq = bh_eq[bh_eq.index < _ts(end)]
        curve = (bh_eq / bh_eq.bfill().iloc[0]).mean(axis=1)
        out["buy_hold_return_%"] = round(100 * float(np.mean(bh)), 2)
        out["buy_hold_max_dd_%"] = round(100 * float((curve / curve.cummax() - 1).min()), 2)
    return out


def load_frames(cfg: dict, refresh: bool = False) -> dict[str, pd.DataFrame]:
    return {s: prepare(load_history(s, "2023-01-01", refresh=refresh), cfg) for s in cfg["symbols"]}


if __name__ == "__main__":
    cfg = load_cfg()
    start = sys.argv[1] if len(sys.argv) > 1 else None
    end = sys.argv[2] if len(sys.argv) > 2 else None
    frames = load_frames(cfg)
    eng = run(frames, cfg, start, end)
    print(json.dumps(metrics(eng, frames, start, end), indent=2))
