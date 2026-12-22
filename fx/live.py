"""Live runner. Same decision path as the backtest; only the driver differs.

  Driver           prices                         calendar                    orders
  HistoricalFeed   cached Dukascopy minutes       backtest substitute         simulated (parity test)
  MT5Feed          MetaTrader 5 minute bars       Forex Factory (live)        MT5Executor (mirrors engine)

Every completed minute: rebuild context from a trailing window (only completed bars),
detect setups on the newest bars with the SAME sweep/news functions, then call the SAME
Engine.consider / Engine.step_minute the backtest calls.

  python -m fx.live --parity EURUSD 2025-10-04 2025-11-23     # prove identical trades
  python -m fx.live --mt5                                     # live on MT5 (Windows)
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

from . import news, sweep
from .backtest import backtest_calendar, cached_m1, context, load_cfg, market_from, run as backtest_run
from .clock import SessionClock
from .engine import Engine

ROOT = Path(__file__).resolve().parent
WINDOW = pd.Timedelta(days=15)        # context warm-up; ATR/H1 structure converge well inside this
MINUTE = 60_000_000_000


class Runner:
    def __init__(self, cfg: dict, symbols: list[str], calendar: news.Calendar, deposit: float, executor=None):
        self.cfg, self.symbols, self.cal = cfg, symbols, calendar
        self.clock = SessionClock(cfg)
        self.eng = Engine(cfg, {}, calendar, deposit)
        self.executor = executor
        self.seen: set = set()
        self.queue: list[dict] = []
        self.ctx: dict = {}
        self.tickets: dict = {}
        self.log_pos = 0
        self.stops: dict = {}

    def _key(self, c):
        return (c["symbol"], c["layer"], str(c.get("sweep_time", c.get("release"))), c["side"], c.get("level"), str(c["time"]))

    def on_minute(self, t: int, windows: dict[str, pd.DataFrame]):
        """t = start of the minute bar that just completed; windows hold bars up to and including t."""
        cfg, eng = self.cfg, self.eng
        boundary = (t + MINUTE) % (5 * MINUTE) == 0 or not self.ctx
        for sym in self.symbols:
            m1 = windows[sym]
            if not len(m1):
                continue
            if boundary or sym not in self.ctx:
                series, m5, m15, obs, h1b = context(sym, m1, cfg)
                self.ctx[sym] = (series, m15, obs)
                sv5 = self.clock.server(m5.index)
                for c in sweep.detect(sym, m5, sv5, m15, obs, h1b, self.clock, cfg, scan_from=max(0, len(m5) - 4)):
                    if self._key(c) not in self.seen:
                        self.seen.add(self._key(c)); self.queue.append(c)
            recent = news.Calendar([e for e in self.cal.events if pd.Timestamp(t, tz="UTC") - pd.Timedelta(minutes=30) <= e <= pd.Timestamp(t, tz="UTC")])
            for c in news.detect(sym, m1, recent, cfg):
                if self._key(c) not in self.seen:
                    self.seen.add(self._key(c)); self.queue.append(c)
            series, m15, obs = self.ctx[sym]
            eng.mk[sym] = market_from(sym, m1, series, m15, obs, cfg)
        sv = eng.roll(t)
        self.queue.sort(key=lambda c: c["time"])        # stable: same tie order as the backtest
        due = [c for c in self.queue if c["time"].value <= t]
        self.queue = [c for c in self.queue if c["time"].value > t]
        paused = (ROOT / "PAUSE").exists()
        for c in due:
            if paused:
                eng._log(t, symbol=c["symbol"], layer=c["layer"], side=c["side"], action="discard", reason="manual_pause")
            elif eng.mk[c["symbol"]].last(t) >= 0:
                eng.consider(c, t, sv)
        eng.step_minute(t, sv)
        self._controls(t)
        self._mirror()

    # ----- manual controls (RUNBOOK) -----
    def _controls(self, t):
        if (ROOT / "FLATTEN").exists():
            self.eng._flatten(t, "manual")
            (ROOT / "FLATTEN").unlink()
        if (ROOT / "CLOSE_WEEK").exists():
            self.eng.week.closed_red = True
            self.eng.week.fail_reasons.append("manual")
            self.eng._flatten(t, "manual_close_week")
            (ROOT / "CLOSE_WEEK").unlink()

    # ----- broker mirror: the engine decides, the executor copies -----
    def _mirror(self):
        new = self.eng.log[self.log_pos:]
        self.log_pos = len(self.eng.log)
        ex = self.executor
        if ex is None:
            return
        for e in new:
            a = e.get("action")
            if a == "armed":
                if e["layer"] == "A":
                    r = ex.place_limit(e["symbol"], e["side"], e["lots"], e["entry"], e["stop"], e["tp2"], "A")
                else:
                    r = ex.place_market(e["symbol"], e["side"], e["lots"], e["stop"], e["tp2"], "B")
                self.tickets[e["id"]] = r.get("ticket")
            elif a == "abort" and self.tickets.get(e.get("id")):
                ex.cancel(self.tickets[e["id"]])
            elif a == "exit" and self.tickets.get(e.get("id")) and e["reason"] not in ("stop", "breakeven_stop", "trail_stop"):
                ex.close(self.tickets[e["id"]], e["symbol"], e["side"], e["lots"], e["layer"])
            elif a == "flatten":
                ex.flatten(e["reason"])
        for p in self.eng.positions:     # stops only ever tighten in the engine; copy them
            tk = self.tickets.get(p["id"])
            if tk and self.stops.get(p["id"]) != p["stop"]:
                ex.modify_stop(tk, p["symbol"], p["stop"], p["tp2"])
                self.stops[p["id"]] = p["stop"]


class HistoricalFeed:
    def __init__(self, data: dict[str, pd.DataFrame]):
        self.data = data
        self.t = {s: d.index.as_unit("ns").asi8 for s, d in data.items()}

    def windows(self, t: int) -> dict[str, pd.DataFrame]:
        out = {}
        for s, d in self.data.items():
            hi = int(np.searchsorted(self.t[s], t, side="right"))
            lo = int(np.searchsorted(self.t[s], t - WINDOW.value, side="left"))
            out[s] = d.iloc[lo:hi]
        return out


class MT5Feed:
    """Completed M1 bars from MetaTrader 5. MT5 bar times are broker server time; ask = bid + spread."""
    def __init__(self, cfg: dict, symbols: list[str]):
        import MetaTrader5 as mt5
        self.mt5, self.cfg, self.symbols = mt5, cfg, symbols
        self.clock = SessionClock(cfg)

    def windows(self) -> tuple[int, dict]:
        mt5, out = self.mt5, {}
        n = int(WINDOW / pd.Timedelta(minutes=1))
        for s in self.symbols:
            r = pd.DataFrame(mt5.copy_rates_from_pos(s, mt5.TIMEFRAME_M1, 1, n))     # pos 1: skip the forming bar
            sv = pd.to_datetime(r.time, unit="s")
            ny = (sv - self.clock.offset).dt.tz_localize(self.clock.tz, ambiguous="NaT", nonexistent="shift_forward")
            idx = pd.DatetimeIndex(ny.dt.tz_convert("UTC")).as_unit("ns")
            pt = mt5.symbol_info(s).point
            df = pd.DataFrame({"open": r.open.to_numpy(), "high": r.high.to_numpy(), "low": r.low.to_numpy(),
                               "close": r.close.to_numpy(), "volume": r.tick_volume.to_numpy().astype(float)}, index=idx)
            sp = r.spread.to_numpy() * pt
            for k in ("open", "high", "low", "close"):
                df["ask_" + k] = df[k] + sp
            out[s] = df[df.index.notna()]
        t = min(int(d.index[-1].value) for d in out.values())
        return t, {s: d[d.index.asi8 <= t] for s, d in out.items()}


def parity(symbols, start, end, deposit=500.0):
    cfg = load_cfg()
    full = {s: cached_m1(s, "2000-01-01", "2100-01-01") for s in symbols}
    cal = backtest_calendar(cfg, full)
    t0 = pd.Timestamp(start, tz="UTC") + WINDOW       # both drivers start after the live warm-up window
    t1 = pd.Timestamp(end, tz="UTC")
    data = {s: d[d.index < t1] for s, d in full.items()}
    bt = backtest_run(cfg, data, deposit, t0, t1, cal=cal)
    feed = HistoricalFeed(data)
    rn = Runner(cfg, symbols, cal, deposit)
    times = np.unique(np.concatenate([feed.t[s] for s in symbols]))
    times = times[(times >= t0.value) & (times < t1.value)]
    for k, t in enumerate(times):
        rn.on_minute(int(t), feed.windows(int(t)))
        if k % 5000 == 0:
            print(f"  live replay {k}/{len(times)}", flush=True)
    events = {k: sum(e.get("action") == k for e in bt.log) for k in ("daily_loss_cap", "target_lock", "flatten")}
    events["recovery_entries"] = sum(c.get("slot") == "recovery" for c in bt.closed)
    norm = lambda log: pd.DataFrame(log).astype(str).reset_index(drop=True)
    logs_same = norm(bt.log).equals(norm(rn.eng.log))
    cols = ["symbol", "layer", "side", "slot", "mult", "open_time", "close_time", "entry", "lots0", "exit_reason", "pnl"]
    a = pd.DataFrame(bt.closed)[cols] if bt.closed else pd.DataFrame(columns=cols)
    b = pd.DataFrame(rn.eng.closed)[cols] if rn.eng.closed else pd.DataFrame(columns=cols)
    a["entry"], b["entry"] = a.entry.round(6), b.entry.round(6)
    same = a.reset_index(drop=True).equals(b.reset_index(drop=True))
    print("\nBACKTEST trades:\n", a.to_string(index=False))
    print("\nLIVE-RUNNER trades:\n", b.to_string(index=False))
    print(f"\nIDENTICAL TRADES: {same}  ({len(a)} vs {len(b)} trades)")
    print(f"IDENTICAL DECISION LOG: {logs_same}  ({len(bt.log)} vs {len(rn.eng.log)} lines)")
    print(f"Exercised in window: {events}")
    out = ROOT / "reports"; out.mkdir(exist_ok=True)
    (out / "parity.json").write_text(json.dumps({"symbols": symbols, "window": [str(t0), str(t1)], "trades": len(a),
        "identical_trades": bool(same), "identical_decision_log": bool(logs_same), "exercised": events}, indent=1))
    return same and logs_same


def parity_auto(symbols, days: int):
    """Pick the busiest window (most trades; ties -> most recovery entries / breaker trips) and prove parity on it."""
    cfg = load_cfg()
    full = {s: cached_m1(s, "2000-01-01", "2100-01-01") for s in symbols}
    eng = backtest_run(cfg, full, 500.0, cal=backtest_calendar(cfg, full))
    tr = pd.DataFrame(eng.closed)
    if not len(tr):
        print("no trades at all: parity cannot be exercised"); return False
    tr["t"] = pd.to_datetime(tr.open_time)
    best, best_score = None, (-1, -1)
    start = max(d.index[0] for d in full.values()) + WINDOW
    end = min(d.index[-1] for d in full.values())
    t = start
    while t + pd.Timedelta(days=days) <= end:
        w = tr[(tr.t >= t + WINDOW) & (tr.t < t + pd.Timedelta(days=days))]
        sc = (len(w), int((w.slot == "recovery").sum()))
        if sc > best_score:
            best, best_score = t, sc
        t += pd.Timedelta(days=7)
    print(f"busiest {days}-day window starts {best.date()}: {best_score[0]} trades, {best_score[1]} recovery entries")
    if best_score[0] < 15:
        print("WARNING: fewer than 15 trades in the busiest window")
    return parity(symbols, str(best.date()), str((best + pd.Timedelta(days=days)).date()))


def live_mt5():
    from .executor_mt5 import MT5Executor
    cfg = load_cfg()
    syms = list(cfg["symbols"])
    ex = MT5Executor(cfg)
    feed = MT5Feed(cfg, syms)
    cal, cal_at = news.Calendar.from_forexfactory(cfg), time.time()
    rn = Runner(cfg, syms, cal, ex.equity(), executor=ex)
    last = None
    while True:
        if time.time() - cal_at > 3600:
            try:
                cal, cal_at = news.Calendar.from_forexfactory(cfg), time.time()
                rn.cal = rn.eng.cal = cal
            except Exception as e:      # keep trading on the last good calendar
                rn.eng._log(int(time.time() * 1e9), action="calendar_error", reason=str(e)[:200])
        t, win = feed.windows()
        if t != last:
            rn.on_minute(t, win)
            last = t
            Path(ROOT / "reports").mkdir(exist_ok=True)
            pd.DataFrame(rn.eng.log).to_csv(ROOT / "reports" / "live_decisions.csv", index=False)
        time.sleep(5)


if __name__ == "__main__":
    a = sys.argv[1:]
    if "--parity-auto" in a:
        i = a.index("--parity-auto")
        sys.exit(0 if parity_auto(a[i + 1].split(","), int(a[i + 2])) else 1)
    elif "--parity" in a:
        i = a.index("--parity")
        ok = parity(a[i + 1].split(","), a[i + 2], a[i + 3])
        sys.exit(0 if ok else 1)
    elif "--mt5" in a:
        live_mt5()
    else:
        print(__doc__)
