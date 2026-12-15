"""Portfolio engine shared by the backtester and the paper trader.

Same code path for both, so paper results can be compared with backtests
one-to-one. Rules:
  * Signals come from a CLOSED bar and fill at the NEXT bar's open (+ slippage).
  * Stops are checked inside each bar using its low; if a bar gaps below the
    stop, the fill is the (worse) open price. If stop and take-profit could
    both have hit in one bar, the stop is assumed (pessimistic).
  * Fees are charged on both sides.
All state is a plain dict so it can be saved to JSON between GitHub Actions runs.
"""
from __future__ import annotations

import copy
from typing import Callable, Optional

from .strategies import ALL, BY_NAME

MlFilter = Callable[[str, str, dict], float]


def new_state(cash: float) -> dict:
    return {
        "cash": cash,
        "starting_cash": cash,
        "positions": {},
        "pending": {},
        "peak_equity": cash,
        "day": None,
        "day_start_equity": cash,
        "halted": False,
        "halt_reason": None,
        "last_price": {},
        "last_bar_time": {},
        "trades": [],
        "equity_log": [],
        "skipped": {"min_notional": 0, "daily_limit": 0, "max_positions": 0, "ml_filter": 0, "halted": 0},
    }


class Engine:
    def __init__(self, cfg: dict, state: Optional[dict] = None, ml_filter: Optional[MlFilter] = None,
                 log_equity_every: int = 1):
        self.cfg = cfg
        self.risk = cfg["risk"]
        self.fee = cfg["fee_rate"]
        self.slip = cfg["slippage"]
        self.s = copy.deepcopy(state) if state else new_state(cfg["starting_cash"])
        self.ml_filter = ml_filter
        self.ml_threshold = cfg.get("ml_filter", {}).get("threshold", 0.5)
        self.log_every = log_equity_every
        self._n = 0

    # ---------- helpers ----------
    def equity(self) -> float:
        s = self.s
        return s["cash"] + sum(p["qty"] * s["last_price"].get(sym, p["entry_price"]) for sym, p in s["positions"].items())

    def _sell(self, sym: str, price: float, t: str, reason: str):
        s = self.s
        p = s["positions"].pop(sym)
        fill = price * (1 - self.slip)
        gross = p["qty"] * fill
        fee = gross * self.fee
        s["cash"] += gross - fee
        cost = p["qty"] * p["entry_price"] + p["entry_fee"]
        pnl = gross - fee - cost
        s["trades"].append({
            "symbol": sym, "strategy": p["strategy"], "entry_time": p["entry_time"], "exit_time": t,
            "entry_price": p["entry_price"], "exit_price": fill, "qty": p["qty"],
            "pnl": pnl, "return": pnl / cost, "bars": p["bars"], "exit_reason": reason,
            "features": p.get("features"),
        })

    def _buy(self, sym: str, open_price: float, t: str, order: dict):
        s = self.s
        strat = BY_NAME[order["strategy"]]
        fill = open_price * (1 + self.slip)
        atr = order["atr"]
        stop = fill - strat.stop_atr * atr
        if stop <= 0 or fill - stop <= 0:
            return
        eq = self.equity()
        qty_risk = eq * self.risk["risk_per_trade"] / (fill - stop)
        notional = min(qty_risk * fill, eq * self.risk["max_position_fraction"], s["cash"] / (1 + self.fee))
        if notional < self.cfg["min_notional"]:
            s["skipped"]["min_notional"] += 1
            return
        qty = notional / fill
        fee = notional * self.fee
        s["cash"] -= notional + fee
        s["positions"][sym] = {
            "qty": qty, "entry_price": fill, "entry_time": t, "entry_fee": fee,
            "stop": stop, "highest": fill, "strategy": strat.name, "bars": 0,
            "take_profit": fill + strat.take_profit_atr * atr if strat.take_profit_atr else None,
            "features": order.get("features"),
        }

    # ---------- main step ----------
    def step(self, t: str, bars: dict):
        """Process one timestamp. bars: {symbol: row dict with ohlc, indicators and signals}."""
        s = self.s
        date = t[:10]

        # 1) fill orders decided on the previous bar, at this bar's open
        for sym, row in bars.items():
            order = s["pending"].pop(sym, None)
            if not order:
                continue
            if order["side"] == "sell" and sym in s["positions"]:
                self._sell(sym, row["open"], t, order["reason"])
            elif order["side"] == "buy" and sym not in s["positions"]:
                self._buy(sym, row["open"], t, order)

        # 2) intrabar stops / take-profits, then trail the stop using this bar
        for sym, row in bars.items():
            p = s["positions"].get(sym)
            if not p:
                continue
            strat = BY_NAME[p["strategy"]]
            p["bars"] += 1
            if row["low"] <= p["stop"]:
                self._sell(sym, min(row["open"], p["stop"]), t, "stop")
                continue
            if p["take_profit"] and row["high"] >= p["take_profit"]:
                self._sell(sym, max(row["open"], p["take_profit"]), t, "take_profit")
                continue
            p["highest"] = max(p["highest"], row["high"])
            if strat.trail_atr:
                p["stop"] = max(p["stop"], p["highest"] - strat.trail_atr * row["atr"])

        # 3) mark to market and update risk limits
        for sym, row in bars.items():
            s["last_price"][sym] = row["close"]
            s["last_bar_time"][sym] = t
        eq = self.equity()
        if s["day"] != date:
            s["day"] = date
            s["day_start_equity"] = s["equity_log"][-1][1] if s["equity_log"] else eq
        s["peak_equity"] = max(s["peak_equity"], eq)
        if not s["halted"] and eq < s["peak_equity"] * (1 - self.risk["max_drawdown_kill"]):
            s["halted"] = True
            s["halt_reason"] = f"drawdown kill switch at {t}: equity {eq:.2f} vs peak {s['peak_equity']:.2f}"
        daily_blocked = eq < s["day_start_equity"] * (1 - self.risk["daily_loss_limit"])
        self._n += 1
        if self._n % self.log_every == 0:
            s["equity_log"].append([t, round(eq, 6)])

        # 4) decide orders for the next bar
        for sym, row in bars.items():
            p = s["positions"].get(sym)
            if p:
                strat = BY_NAME[p["strategy"]]
                if row.get(f"{strat.name}_exit"):
                    s["pending"][sym] = {"side": "sell", "reason": "signal"}
                elif strat.max_bars and p["bars"] >= strat.max_bars:
                    s["pending"][sym] = {"side": "sell", "reason": "time"}
                continue
            if sym in s["pending"]:
                continue
            strat = next((st for st in ALL if row.get(f"{st.name}_entry")), None)
            if not strat:
                continue
            if s["halted"]:
                s["skipped"]["halted"] += 1
                continue
            if daily_blocked:
                s["skipped"]["daily_limit"] += 1
                continue
            n_open = len(s["positions"]) + sum(1 for o in s["pending"].values() if o["side"] == "buy")
            if n_open >= self.risk["max_open_positions"]:
                s["skipped"]["max_positions"] += 1
                continue
            features = row.get("_features")
            if self.ml_filter is not None:
                prob = self.ml_filter(sym, strat.name, row)
                if prob < self.ml_threshold:
                    s["skipped"]["ml_filter"] += 1
                    continue
            s["pending"][sym] = {"side": "buy", "strategy": strat.name, "atr": row["atr"], "features": features}
