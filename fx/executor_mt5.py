"""Executor: MetaTrader 5 bridge (Windows only, `pip install MetaTrader5`).

Every order carries the layer's magic number (config execution.magic) so Layer A and B are
attributable. Limit orders for Layer A, market orders for Layer B. Deviation 0.5 pip,
retry cap 2, then abandon and log. Expected vs actual fill price is returned for the
slippage tracker. Not used by the backtest (which simulates fills on bid/ask minutes)."""
from __future__ import annotations

import logging
import math

log = logging.getLogger("fx.executor")


class MT5Executor:
    def __init__(self, cfg: dict):
        import MetaTrader5 as mt5   # noqa: imported lazily: Windows-only package
        self.mt5, self.cfg = mt5, cfg
        if not mt5.initialize():
            raise RuntimeError(f"MT5 initialize failed: {mt5.last_error()}")
        info = mt5.account_info()
        self.account_currency = info.currency          # 'USC' etc. switches the cent divisor
        ex = cfg["execution"]
        self.retry_cap, self.dev_pips = ex["retry_cap"], ex["deviation_pips"]

    # -- account / market data --
    def equity(self) -> float:
        return self.mt5.account_info().equity

    def tick(self, symbol: str):
        return self.mt5.symbol_info_tick(symbol)

    def _points(self, symbol: str, pips: float) -> int:
        info = self.mt5.symbol_info(symbol)
        pip = 0.01 if symbol.endswith("JPY") else 0.0001
        return max(1, int(round(pips * pip / info.point)))

    def _send(self, req: dict, expected: float) -> dict:
        mt5 = self.mt5
        for attempt in range(self.retry_cap + 1):
            res = mt5.order_send(req)
            if res is not None and res.retcode in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_PLACED):
                return {"ok": True, "ticket": res.order, "price": res.price or expected, "expected": expected,
                        "retcode": res.retcode}
            log.warning("order_send attempt %d failed: %s", attempt + 1, None if res is None else res.comment)
            if req["action"] == mt5.TRADE_ACTION_DEAL:
                t = self.tick(req["symbol"])
                req["price"] = t.ask if req["type"] == mt5.ORDER_TYPE_BUY else t.bid
        log.error("abandoned after %d retries: %s", self.retry_cap, req)
        return {"ok": False, "expected": expected}

    # -- orders --
    def place_limit(self, symbol: str, side: int, lots: float, price: float, sl: float, tp: float | None,
                    layer: str, expire_ts: int | None = None) -> dict:
        mt5 = self.mt5
        req = {"action": mt5.TRADE_ACTION_PENDING, "symbol": symbol, "volume": lots, "price": price, "sl": sl,
               "tp": tp or 0.0, "type": mt5.ORDER_TYPE_BUY_LIMIT if side == 1 else mt5.ORDER_TYPE_SELL_LIMIT,
               "magic": self.cfg["execution"]["magic"][layer], "comment": f"fx-{layer}",
               "type_time": mt5.ORDER_TIME_SPECIFIED if expire_ts else mt5.ORDER_TIME_GTC,
               "expiration": expire_ts or 0, "type_filling": mt5.ORDER_FILLING_RETURN}
        return self._send(req, price)

    def place_market(self, symbol: str, side: int, lots: float, sl: float, tp: float | None, layer: str) -> dict:
        mt5 = self.mt5
        t = self.tick(symbol)
        price = t.ask if side == 1 else t.bid
        req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": symbol, "volume": lots, "price": price, "sl": sl,
               "tp": tp or 0.0, "type": mt5.ORDER_TYPE_BUY if side == 1 else mt5.ORDER_TYPE_SELL,
               "deviation": self._points(symbol, self.dev_pips), "magic": self.cfg["execution"]["magic"][layer],
               "comment": f"fx-{layer}", "type_filling": mt5.ORDER_FILLING_IOC}
        return self._send(req, price)

    def cancel(self, ticket: int) -> dict:
        return self._send({"action": self.mt5.TRADE_ACTION_REMOVE, "order": ticket}, math.nan)

    def modify_stop(self, ticket: int, symbol: str, sl: float, tp: float | None) -> dict:
        """Tighten only: the engine never sends a wider stop (contract S5)."""
        return self._send({"action": self.mt5.TRADE_ACTION_SLTP, "position": ticket, "symbol": symbol,
                           "sl": sl, "tp": tp or 0.0}, sl)

    def close(self, ticket: int, symbol: str, side: int, lots: float, layer: str) -> dict:
        """Full or partial close (partial = lots smaller than the position volume)."""
        mt5 = self.mt5
        t = self.tick(symbol)
        price = t.bid if side == 1 else t.ask
        req = {"action": mt5.TRADE_ACTION_DEAL, "position": ticket, "symbol": symbol, "volume": lots,
               "type": mt5.ORDER_TYPE_SELL if side == 1 else mt5.ORDER_TYPE_BUY, "price": price,
               "deviation": self._points(symbol, self.dev_pips), "magic": self.cfg["execution"]["magic"][layer],
               "type_filling": mt5.ORDER_FILLING_IOC}
        return self._send(req, price)

    def flatten(self, reason: str) -> list[dict]:
        out = []
        for o in self.mt5.orders_get() or []:
            out.append(self.cancel(o.ticket))
        for p in self.mt5.positions_get() or []:
            side = 1 if p.type == self.mt5.POSITION_TYPE_BUY else -1
            layer = "A" if p.magic == self.cfg["execution"]["magic"]["A"] else "B"
            out.append(self.close(p.ticket, p.symbol, side, p.volume, layer))
        log.warning("flatten (%s): %d actions", reason, len(out))
        return out
