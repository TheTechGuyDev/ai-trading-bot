"""Gold paper accounts (hourly candles, basket engine from bot/grid.py).

  gold_safe   : improved basket bot (follows gold's 50-day trend, max 3 trades, loss limit)
  gold_friend : replica of the sell-only layered style (no loss limit), for comparison

Prices: Coinbase PAXG-USD (a token backed 1:1 by physical gold, tracks XAU/USD closely).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from . import notify
from .data import drop_unclosed, fetch_candles
from .grid import GridEngine, new_state

ROOT = Path(__file__).resolve().parent.parent
SYMBOL = "PAXG-USD"
WARMUP_HOURS = 1500  # 50-day average needs 1200 hourly candles
ACCOUNTS = {
    "gold_safe": {"mode": "trend", "step_pct": 0.003, "tp_pct": 0.003, "stop_pct": 0.04,
                  "max_layers": 3, "layer_frac": 0.2},
    "gold_friend": {"mode": "sell_only", "step_pct": 0.004, "tp_pct": 0.003, "stop_pct": 9.0,
                    "max_layers": 99, "layer_frac": 0.2},
}
TITLES = {"gold_safe": "Gold: safe basket", "gold_friend": "Gold: friend's style (sell only)"}


def fetch_gold() -> pd.DataFrame:
    now = datetime.now(timezone.utc)
    df = drop_unclosed(fetch_candles(SYMBOL, now - timedelta(hours=WARMUP_HOURS), now, 3600), 3600, now)
    df["sma"] = df.close.rolling(50 * 24).mean()
    return df.dropna()


def events(name: str, before: dict, after: dict, equity: float) -> list[str]:
    """Gold trades many small baskets a day, so only losses that hit the limit and
    the kill switch send a message. Every basket is still on the dashboard."""
    label = TITLES[name]
    msgs = []
    for t in after["trades"][len(before["trades"]):]:
        if t["exit_reason"] != "loss_limit":
            continue
        win = t["pnl"] > 0
        msgs.append(f"{'✅' if win else '🔴'} <b>Gold basket closed</b>  ·  paper, {label}\n"
                    f"{'Sell' if t['side'] == 'short' else 'Buy'} basket of {t['layers']} trade(s), "
                    f"avg ${t['avg_entry']:,.2f} → ${t['exit_price']:,.2f}\n"
                    f"Result: <b>{100 * t['return']:+.2f}%</b> ({'+' if win else '-'}${abs(t['pnl']):,.4f})"
                    f"{'  ·  loss limit hit' if t['exit_reason'] == 'loss_limit' else ''}\n"
                    f"Balance: ${equity:,.2f}")
    if after.get("halted") and not before.get("halted"):
        msgs.append(f"⛔ <b>Kill switch triggered</b>  ·  paper, {label}\n{after.get('halt_reason')}")
    return msgs


def step_gold(cfg: dict, df: pd.DataFrame, reset: bool) -> list[str]:
    out = []
    for name, params in ACCOUNTS.items():
        path = ROOT / "state" / f"paper_{name}.json"
        if reset or not path.exists():
            state = new_state(cfg["starting_cash"])
            state["started_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            state["last_processed"] = None
            fresh = True
        else:
            state = json.loads(path.read_text())
            fresh = False
        before = json.loads(json.dumps(state))
        g = GridEngine(params, state=state, max_drawdown_kill=0.30)
        last = state.get("last_processed")
        new = df.iloc[-1:] if last is None else df[df.index > pd.Timestamp(last)]
        for t, r in new.iterrows():
            ts = t.strftime("%Y-%m-%dT%H:%M:%SZ")
            g.step(ts, "XAU", {"open": r.open, "high": r.high, "low": r.low, "close": r.close,
                               "trend_up": bool(r.close > r.sma)})
            g.s["last_processed"] = ts
        if len(new) == 0 and not fresh:
            out.append(f"[{name}] no new candle closed yet; nothing to save")
            continue
        path.write_text(json.dumps(g.s, indent=1))
        msgs = events(name, before, g.s, g.equity())
        for m in msgs:
            notify.send(m)
        out.append(f"[{name}] processed {len(new)} candle(s); equity {g.equity():.4f}; "
                   f"open baskets {[(k, b['side'], len(b['layers'])) for k, b in g.s['baskets'].items()]}; alerts {len(msgs)}")
    return out
