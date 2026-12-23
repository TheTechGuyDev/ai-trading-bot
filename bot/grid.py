"""Gold "basket" engine: an improved version of the layered sell style.

How it trades (one basket at a time per symbol):
  * Direction comes from the 50-day trend: below the 50-day average -> SELL baskets,
    above -> BUY baskets ("sell_only" mode reproduces the original style).
  * The first trade opens at the next candle's open after a closed candle allows it.
  * If price moves `step_pct` against the newest trade, another trade is added at that
    level (like a sell-limit / buy-limit order), up to `max_layers` trades.
  * The whole basket closes together once price comes back `tp_pct` past the
    basket's average entry (profit), or moves `stop_pct` against the average (loss
    limit). This hard limit is what the original style lacks.
  * Each trade's size is `layer_frac` x equity when the basket starts.
Pessimistic fills: within one candle, adverse adds and the loss limit are checked
before the profit target. All state is a plain dict, saved between runs.
"""
from __future__ import annotations

import copy

DEFAULT = {
    "mode": "trend",        # "trend" (sell below / buy above 50-day avg) or "sell_only"
    "step_pct": 0.005,      # add a trade every 0.5% against the basket
    "tp_pct": 0.004,        # close basket 0.4% past its average entry (profit)
    "stop_pct": 0.025,      # close basket 2.5% against its average entry (loss limit)
    "max_layers": 5,
    "layer_frac": 0.4,      # each trade's size as a fraction of equity (0.4 = 40%)
    "fee_rate": 0.0004,     # per side (Bybit maker/taker mix, or broker spread)
    "slippage": 0.0001,
    "funding_rate_8h": 0.0001,
    "bar_hours": 1,
}


def new_state(cash: float) -> dict:
    return {"cash": cash, "starting_cash": cash, "baskets": {}, "pending": {}, "trades": [],
            "equity_log": [], "last_price": {}, "peak_equity": cash, "halted": False, "halt_reason": None,
            "max_layers_seen": 0}


class GridEngine:
    def __init__(self, params: dict | None = None, state: dict | None = None, cash: float = 20.0,
                 max_drawdown_kill: float = 0.30):
        self.p = {**DEFAULT, **(params or {})}
        self.s = copy.deepcopy(state) if state else new_state(cash)
        self.kill = max_drawdown_kill
        self.funding_per_bar = self.p["funding_rate_8h"] * self.p["bar_hours"] / 8

    # basket value: collateral back + profit, minus accrued funding
    @staticmethod
    def _pnl(b: dict, price: float) -> float:
        d = 1 if b["side"] == "long" else -1
        return sum(d * (price - e) * q for e, q in b["layers"])

    def equity(self) -> float:
        s = self.s
        return s["cash"] + sum(self._pnl(b, s["last_price"].get(sym, b["layers"][0][0])) - b["costs"]
                               for sym, b in s["baskets"].items())

    def _add(self, b: dict, price: float):
        q = b["layer_notional"] / price
        b["layers"].append((price, q))
        b["costs"] += b["layer_notional"] * (self.p["fee_rate"])

    def _close(self, sym: str, price: float, t: str, reason: str):
        s = self.s
        b = s["baskets"].pop(sym)
        d = 1 if b["side"] == "long" else -1
        fill = price * (1 - d * self.p["slippage"])
        qty = sum(q for _, q in b["layers"])
        exit_fee = qty * fill * self.p["fee_rate"]
        pnl = self._pnl(b, fill) - b["costs"] - exit_fee
        s["cash"] += pnl
        avg = sum(e * q for e, q in b["layers"]) / qty
        s["trades"].append({"symbol": sym, "side": b["side"], "entry_time": b["opened"], "exit_time": t,
                            "layers": len(b["layers"]), "avg_entry": avg, "exit_price": fill, "qty": qty,
                            "pnl": pnl, "return": pnl / b["equity_at_open"], "exit_reason": reason,
                            "bars": b["bars"]})

    def step(self, t: str, sym: str, row: dict):
        """row: open, high, low, close, trend_up (bool: close above the 50-day average)."""
        s, p = self.s, self.p
        # 1) open a basket decided on the previous candle
        order = s["pending"].pop(sym, None)
        if order and sym not in s["baskets"]:
            d = 1 if order["side"] == "long" else -1
            fill = row["open"] * (1 + d * p["slippage"])
            eq = self.equity()
            b = {"side": order["side"], "layers": [], "costs": 0.0, "opened": t, "bars": 0,
                 "layer_notional": eq * p["layer_frac"], "equity_at_open": eq}
            self._add(b, fill)
            b["touched"] = True
            s["baskets"][sym] = b

        # 2) manage an open basket inside this candle
        b = s["baskets"].get(sym)
        if b:
            b["bars"] += 1
            d = 1 if b["side"] == "long" else -1
            adverse = row["low"] if d == 1 else row["high"]
            favour = row["high"] if d == 1 else row["low"]
            while len(b["layers"]) < p["max_layers"]:
                nxt = b["layers"][-1][0] * (1 - d * p["step_pct"])
                if (d == 1 and adverse <= nxt) or (d == -1 and adverse >= nxt):
                    self._add(b, nxt)
                    b["touched"] = True
                else:
                    break
            s["max_layers_seen"] = max(s["max_layers_seen"], len(b["layers"]))
            qty = sum(q for _, q in b["layers"])
            avg = sum(e * q for e, q in b["layers"]) / qty
            b["costs"] += qty * row["close"] * self.funding_per_bar
            stop = avg * (1 - d * p["stop_pct"])
            tp = avg * (1 + d * p["tp_pct"])
            b["avg"], b["stop"], b["tp"] = avg, stop, tp   # shown on the dashboard
            if (d == 1 and adverse <= stop) or (d == -1 and adverse >= stop):
                gap = row["open"] if ((d == 1 and row["open"] < stop) or (d == -1 and row["open"] > stop)) else stop
                self._close(sym, gap, t, "loss_limit")
            elif (d == 1 and favour >= tp) or (d == -1 and favour <= tp):
                # A candle only gives its high and low, not which came first. If this candle opened
                # the basket or added a trade, assume the profit target was not reached afterwards.
                if not b.pop("touched", False):
                    self._close(sym, tp, t, "profit")
            if sym in s["baskets"]:
                s["baskets"][sym].pop("touched", None)

        # 3) mark, risk, log
        s["last_price"][sym] = row["close"]
        eq = self.equity()
        s["peak_equity"] = max(s["peak_equity"], eq)
        if not s["halted"] and eq < s["peak_equity"] * (1 - self.kill):
            s["halted"] = True
            s["halt_reason"] = f"drawdown kill switch at {t}: equity {eq:.2f} vs peak {s['peak_equity']:.2f}"
        s["equity_log"].append([t, round(eq, 6)])

        # 4) decide a new basket for the next candle
        if sym not in s["baskets"] and sym not in s["pending"] and not s["halted"]:
            if p["mode"] == "sell_only":
                side = "short"
            else:
                side = "long" if row["trend_up"] else "short"
            s["pending"][sym] = {"side": side}
