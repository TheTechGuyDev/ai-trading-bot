"""Paper trader: one run = catch up on every hourly candle closed since the last run.

Runs on GitHub Actions every hour. Uses live public prices and the same Engine as
the backtester, with fake money. State lives in state/paper_state.json and is
committed back to the repo after each run, along with human-readable reports.

Crypto (long + short): "ai" (AI filter on) and "base" (filter off), so we can see
whether the filter really helps. Gold: "gold_ai" (same Engine on PAXG 4h candles, cfg["gold"]
overrides) and "gold_friend" (basket replica, bot/paper_gold.py).

  python -m bot.paper            # process new candles for both accounts
  python -m bot.paper --reset    # start fresh paper accounts
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from .backtest import FEATURES, frame_rows, load_cfg, prepare
from .data import drop_unclosed, fetch_candles
from .engine import Engine, new_state
from . import notify
from .ml import load_filter
from .paper_gold import fetch_gold, step_gold

ROOT = Path(__file__).resolve().parent.parent
ACCOUNTS = {"ai": True, "base": False}  # account name -> AI filter on?
HISTORY_BARS = 6000  # hourly candles: enough warm-up for the 50-day trend filter and EMA200


def fetch_recent(cfg: dict) -> dict[str, pd.DataFrame]:
    now = datetime.now(timezone.utc)
    start = now - timedelta(hours=HISTORY_BARS)
    return {s: prepare(drop_unclosed(fetch_candles(s, start, now, 3600), 3600, now), cfg) for s in cfg["symbols"]}


def write_reports(state: dict, out: Path, title: str):
    out.mkdir(parents=True, exist_ok=True)
    REPORTS = out
    trades = pd.DataFrame(state["trades"]).drop(columns=["features"], errors="ignore")
    trades.to_csv(REPORTS / "paper_trades.csv", index=False)
    eq = pd.DataFrame(state["equity_log"], columns=["time", "equity"])
    eq.to_csv(REPORTS / "paper_equity.csv", index=False)

    start_cash = state["starting_cash"]
    equity = eq.equity.iloc[-1] if len(eq) else start_cash
    peak = eq.equity.cummax() if len(eq) else pd.Series([start_cash])
    max_dd = float((eq.equity / peak - 1).min()) if len(eq) else 0.0
    wins = (trades.pnl > 0).sum() if len(trades) else 0
    lines = [
        f"# Paper trading status: {title}",
        "",
        f"_Updated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC. Fake money only._",
        "",
        f"| | |", "|---|---|",
        f"| Started | {state.get('started_at', '-')} |",
        f"| Starting balance | ${start_cash:,.2f} |",
        f"| Current equity | **${equity:,.2f}** ({100 * (equity / start_cash - 1):+.2f}%) |",
        f"| Max drawdown | {100 * max_dd:.2f}% |",
        f"| Closed trades | {len(trades)} (wins: {wins}) |",
        f"| Kill switch | {'TRIGGERED: ' + str(state['halt_reason']) if state['halted'] else 'off'} |",
        f"| Last candle processed | {state.get('last_processed', '-')} |",
        "",
        "## Open positions",
        "",
    ]
    if state["positions"]:
        lines += ["| Symbol | Strategy | Entry | Now | Stop | P&L |", "|---|---|---|---|---|---|"]
        for sym, p in state["positions"].items():
            px = state["last_price"].get(sym, p["entry_price"])
            lines.append(f"| {sym} | {p['strategy']} | {p['entry_price']:.4f} | {px:.4f} | {p['stop']:.4f} | "
                         f"{100 * (px / p['entry_price'] - 1):+.2f}% |")
    else:
        lines.append("None.")
    lines += ["", "## Last 15 closed trades", ""]
    if len(trades):
        lines += ["| Symbol | Strategy | Entry time | Exit time | Return | P&L $ | Exit reason |",
                  "|---|---|---|---|---|---|---|"]
        for _, t in trades.tail(15).iloc[::-1].iterrows():
            lines.append(f"| {t.symbol} | {t.strategy} | {t.entry_time} | {t.exit_time} | "
                         f"{100 * t['return']:+.2f}% | {t.pnl:+.4f} | {t.exit_reason} |")
    else:
        lines.append("None yet.")
    (REPORTS / "STATUS.md").write_text("\n".join(lines) + "\n")


def gold_cfg(cfg: dict) -> dict:
    return {**cfg, **{k: v for k, v in cfg["gold"].items() if not k.startswith("_")}}


def step_account(name: str, use_ml: bool, cfg: dict, frames: dict, reset: bool, title: str | None = None) -> str:
    STATE = ROOT / "state" / f"paper_{name}.json"
    if reset or not STATE.exists():
        state = new_state(cfg["starting_cash"])
        state["started_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        state["last_processed"] = None
    else:
        state = json.loads(STATE.read_text())

    ml = load_filter() if use_ml else None
    if use_ml and ml is None:
        raise SystemExit("AI filter enabled but models/filter.txt is missing: run python -m bot.ml train")
    before = json.loads(json.dumps(state))
    eng = Engine(cfg, state=state, ml_filter=ml)

    last = state.get("last_processed")
    if last is None:
        # first run: start from the most recent closed candle, no history replay
        start = min(df.index[-1] for df in frames.values())
    else:
        start = pd.Timestamp(last) + pd.Timedelta(hours=cfg["bar_hours"])
    n = 0
    for t, bars in frame_rows(frames, start=start):
        eng.step(t, bars)
        eng.s["last_processed"] = t
        n += 1

    if n == 0 and not reset and STATE.exists():
        return f"[{name}] no new candle closed yet; nothing to save"
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(eng.s, indent=1))
    alerts = notify.trade_events(name, before, eng.s, eng.equity())
    for msg in alerts:
        notify.send(msg)
    title = title or ("AI filter ON" if use_ml else "no AI filter (baseline)")
    write_reports(eng.s, ROOT / "reports" / name, title)
    return (f"[{name}] processed {n} new candle(s); equity {eng.equity():.4f}; "
            f"open {list(eng.s['positions'])}; pending {eng.s['pending']}; "
            f"alerts {len(alerts)}{'' if notify.enabled() else ' (telegram not set up)'}")


def main(argv: list[str]):
    cfg = load_cfg()
    frames = fetch_recent(cfg)
    reset = "--reset" in argv
    for name, use_ml in ACCOUNTS.items():
        print(step_account(name, use_ml, cfg, frames, reset))
    gcfg = gold_cfg(cfg)
    print(step_account("gold_ai", False, gcfg, fetch_recent(gcfg), reset or "--reset-gold" in argv, "Gold: trend engine"))
    # gold basket comparison account: started fresh the first time (or with --reset-gold)
    for line in step_gold(cfg, fetch_gold(), reset or "--reset-gold" in argv):
        print(line)


if __name__ == "__main__":
    main(sys.argv[1:])
