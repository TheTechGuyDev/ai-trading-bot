"""Event engine: candidates -> gate -> orders -> fills -> management, for any capital.
One engine for backtest (SimFeed) and live (executor_mt5). Every decision is logged."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .clock import SessionClock
from .risk import Day, Recovery, Week
from .scoring import score as score_fn
from .sizing import base_risk, pip_value_per_lot, size
from .structure import fresh_ob_near, pip_size


class Market:
    """Per-symbol minute arrays (bid OHLC, ask OHLC, volume) plus context mapped to minutes."""

    def __init__(self, symbol: str, m1: pd.DataFrame, ctx: dict, cfg: dict):
        self.symbol, self.pip = symbol, pip_size(symbol)
        self.t = m1.index.as_unit("ns").asi8
        for k in ("open", "high", "low", "close", "ask_open", "ask_high", "ask_low", "ask_close", "volume"):
            setattr(self, k, m1[k].to_numpy())
        sp = (m1.ask_close - m1.close) / self.pip
        self.spread = sp.to_numpy()
        self.spread_med = sp.rolling(cfg["invalidation"]["spread_median_minutes"], min_periods=5).median().shift(1).to_numpy()
        self.atr5, self.atr5_ratio = ctx["atr5"], ctx["atr5_ratio"]          # aligned to minutes (last closed M5)
        self.atr15_ratio, self.h1 = ctx["atr15_ratio"], ctx["h1"]
        self.m15, self.obs = ctx["m15"], ctx["obs"]
        self.cls = cfg["symbols"][symbol]["class"]

    def at(self, t: int) -> int:
        """Index of the minute bar starting at t, or -1."""
        i = np.searchsorted(self.t, t)
        return i if i < len(self.t) and self.t[i] == t else -1

    def last(self, t: int) -> int:
        """Index of the last bar starting at or before t."""
        return int(np.searchsorted(self.t, t, side="right")) - 1


class Engine:
    def __init__(self, cfg: dict, markets: dict[str, Market], calendar, deposit: float):
        self.cfg, self.mk, self.cal = cfg, markets, calendar
        self.clock = SessionClock(cfg)
        self.deposit = self.balance = deposit
        self.positions: list[dict] = []
        self.pending: list[dict] = []
        self.closed: list[dict] = []
        self.log: list[dict] = []
        self.weeks: list[dict] = []
        self.curve: list[tuple] = []
        self.rec = Recovery(cfg)
        self.week: Week | None = None
        self.day: Day | None = None
        self.prev_day_red = False
        self.anomaly: dict[str, int] = {}
        self.slippage: list[float] = []
        self._pid = 0

    # ---------- helpers ----------
    def conv(self, symbol: str, t: int) -> float:
        """Quote currency -> USD."""
        q = symbol[3:]
        if q == "USD":
            return 1.0
        ref = {"JPY": "USDJPY", "CAD": "USDCAD", "GBP": "GBPUSD"}[q]
        m = self.mk[ref]
        px = m.close[max(m.last(t), 0)]
        return px if q == "GBP" else 1.0 / px

    def mtm(self, t: int) -> float:
        eq = self.balance
        for p in self.positions:
            m = self.mk[p["symbol"]]
            i = m.last(t)
            px = m.close[i] if p["side"] == 1 else m.ask_close[i]
            eq += (px - p["entry"]) * p["side"] * p["lots"] * self.cfg["sizing"]["contract_size"] * p["conv"]
        return eq

    def floor(self) -> float:
        r = self.cfg["recovery"]
        tbl = {float(k): v for k, v in r.get("floor_by_base_risk", {}).items()}
        return tbl.get(self.cfg["sizing"]["base_risk"], r["weekly_loss_floor"])

    def guard(self) -> float:
        return self.floor() + self.cfg["breakers"]["guard_above_floor"]

    def standard_spread(self, m, i) -> bool:
        a = self.cfg["account"]
        if a.get("spread_regime") != "raw":
            return False
        med = m.spread_med[i]
        return math.isfinite(med) and med > a["raw_max_spread"][m.cls]

    def correlated_exposure(self, c, t) -> int:
        """Open/pending trades that share a currency with the candidate AND move with it
        (rolling corr of hourly returns, sign-adjusted for direction) >= threshold."""
        b = self.cfg["breakers"]
        cur = {c["symbol"][:3], c["symbol"][3:]}
        n = 0
        for p in self.positions + self.pending:
            if not cur & {p["symbol"][:3], p["symbol"][3:]}:
                continue
            if p["symbol"] == c["symbol"]:
                rho = 1.0
            else:
                rho = self._corr(c["symbol"], p["symbol"], t, b["corr_window_days"])
            if rho * c["side"] * p["side"] >= b["corr_threshold"]:
                n += 1
        return n

    def _corr(self, a, b, t, days):
        def hourly(sym):
            m = self.mk[sym]
            lo = int(np.searchsorted(m.t, t - days * 86_400_000_000_000))
            hi = int(np.searchsorted(m.t, t))
            sl = slice(lo, hi)
            return pd.Series(m.close[sl], index=pd.to_datetime(m.t[sl], utc=True)).resample("1h").last().pct_change()
        if a not in self.mk or b not in self.mk:
            return 1.0          # unknown -> treat as fully correlated (fewer trades)
        x = pd.concat([hourly(a), hourly(b)], axis=1).dropna()
        return float(x.corr().iloc[0, 1]) if len(x) > 24 else 1.0

    def anomaly_recent(self, m, i) -> bool:
        """Spread/feed anomaly pause: blocked until `clean_ticks` consecutive clean bars."""
        b = self.cfg["breakers"]
        for k in range(max(0, i - b["clean_ticks"] + 1), i + 1):
            med = m.spread_med[k]
            if math.isfinite(med) and m.spread[k] > b["anomaly_spread_x"] * max(med, 0.1):
                return True
        return False

    def _log(self, t, **kw):
        kw["time"] = str(pd.Timestamp(t, tz="UTC"))
        self.log.append(kw)

    # ---------- calendar rollover ----------
    def roll(self, t: int):
        sv = self.clock.server(pd.DatetimeIndex([pd.Timestamp(t, tz="UTC")]))[0]
        wk, dk = self.clock.week_key(sv), self.clock.day_key(sv)
        if self.week is None or wk != self.week.key:
            if self.week is not None:
                self._close_week(t - 60_000_000_000)
                self.week_open_recovery = (self.cfg["recovery"].get("week_open_recovery")
                                           and self.weeks[-1]["end_equity"] < self.weeks[-1]["start_equity"])
            self.week = Week(wk, self.mtm(t - 60_000_000_000))
            self.rec.new_week()
            self.prev_day_red = False
        if self.day is None or dk != self.day.key:
            if self.day is not None and self.day.traded:
                red = self.day.realized < 0
                self.week.red_days = self.week.red_days + 1 if red else 0
                if self.week.red_days >= self.cfg["breakers"]["red_days_to_derisk"]:
                    self.week.derisk = True
            self.day = Day(dk, self.mtm(t - 60_000_000_000))
        return sv

    def _close_week(self, t):
        w, end = self.week, self.mtm(t)
        self.weeks.append({"week": w.key, "start_equity": round(w.start, 2), "end_equity": round(end, 2),
                           "return_%": round(100 * (end / w.start - 1), 3), "r_multiple": round(w.r_sum, 2),
                           "green": end > w.start, "trades": w.trades, "executions": w.executions,
                           "recovery_steps_used": self.rec.used_week, "locked": w.locked, "flattened": w.flattened,
                           "closed_red_by_guard": w.closed_red, "failed_conditions": ";".join(w.fail_reasons)})

    # ---------- gate ----------
    def consider(self, c: dict, t: int, sv: pd.Timestamp):
        cfg, w, d = self.cfg, self.week, self.day
        m = self.mk[c["symbol"]]
        i = m.last(t - 60_000_000_000)      # last completed minute: the decision never sees minute t
        if c.get("status") == "discard":
            self._log(t, symbol=c["symbol"], layer=c["layer"], side=c["side"], action="discard", reason=c["reason"])
            return
        reasons = []
        window = self.clock.entry_allowed(sv)
        if window is None and not (c["layer"] == "B" and cfg["layer_b"]["window_exempt"] and sv.weekday() < 5):
            reasons.append("outside_window")
        if w.closed_red: reasons.append("week_closed_red")
        if w.flattened: reasons.append("week_flattened_30pct")
        if w.locked: reasons.append("target_lock_25pct")
        if self.anomaly_recent(m, i): reasons.append("feed_anomaly_pause")
        if self.standard_spread(m, i): reasons.append("standard_account_spread")
        if self.correlated_exposure(c, t) >= cfg["breakers"]["max_per_currency"]: reasons.append("currency_correlation_cap")
        same = sum(p["symbol"] == c["symbol"] for p in self.positions + self.pending)
        if same >= cfg["breakers"]["max_per_symbol"]: reasons.append("max_per_symbol")
        if len(self.positions) + len(self.pending) >= cfg["breakers"]["max_total"]: reasons.append("max_total")
        if c["layer"] == "B":
            if any(ct >= c["release"].value for ct in d.a_winner_closes):
                reasons.append("layer_b_barred_a_winner")
        # entry, stop, targets
        spread_px = m.spread[i] * m.pip
        if c["layer"] == "A":
            entry = c["limit"]
            stop = c["sweep_extreme"] + c["side"] * -1 * (cfg["layer_a"]["stop_buffer_pips"] * m.pip + spread_px)
        else:
            entry = m.close[i] if c["side"] == -1 else m.ask_close[i]     # estimate; fills at next open
            stop = c["sweep_extreme"] - c["side"] * (c["stop_buffer"] + spread_px)
        R = abs(entry - stop)
        if R <= 0 or (stop - entry) * c["side"] >= 0:
            reasons.append("bad_stop")
            R = max(R, m.pip)
        tp1, tp2, tp2_r = self._targets(c, entry, R)
        if self._planned_winner(tp2_r) < cfg["exits"]["min_full_winner_r"]:
            reasons.append("planned_winner_below_min_r")
        # score
        if c["layer"] == "B":
            c["h1_bias"] = int(m.h1[i])
            c["fresh"] = fresh_ob_near(m.obs, m.m15, pd.Timestamp(t, tz="UTC"), c["side"], entry,
                                       cfg["layer_a"]["ob_max_distance_pips"] * m.pip,
                                       pd.Timedelta(hours=cfg["layer_a"]["ob_max_age_hours"]))
            c["window"] = window
        mx = cfg["invalidation"]["max_spread_major" if m.cls == "major" else "max_spread_cross"]
        sc, comp = score_fn(c, {"affinity": self.clock.affinity(c["symbol"], window), "h1_bias": c["h1_bias"],
                                "fresh": c["fresh"], "entry": entry, "pip": m.pip, "atr_ratio": m.atr5_ratio[i],
                                "spread_ok": m.spread[i] <= mx}, cfg)
        if sc < cfg["scoring"]["arm_floor"]:
            reasons.append(f"score_below_floor")
        # slot
        key = (c["symbol"], c["side"])
        rec_enabled = not (w.derisk or self.mtm(t - 60_000_000_000) <= w.start * (1 - self.floor()))
        mult, step = self.rec.multiplier(key, rec_enabled)
        slot = None
        week_open = step is None and getattr(self, "week_open_recovery", False) and rec_enabled
        if week_open:
            mult, step, slot = cfg["recovery"]["week_open_mult"], -1, "recovery"
        elif step is not None:
            slot = "recovery"
        elif ((c["layer"] not in cfg["scoring"]["arm_window_layers"] or self.clock.in_arm_window(sv))
              and w.primaries < cfg["scoring"]["primary_slots"]):
            slot = "primary"
        elif (self.clock.reserve_released(sv) and w.reserve < cfg["scoring"]["reserve_slots"]
              and self.mtm(t - 60_000_000_000) < w.start * (1 + cfg["target_lock"]["stop_new"])):
            slot = "reserve"
        if slot is None: reasons.append("no_slot")
        if d.loss_hit and slot != "recovery": reasons.append("daily_loss_cap")
        if w.executions >= cfg["scoring"]["max_executions_week"] and sc < cfg["scoring"]["over_cap_min_score"]:
            reasons.append("execution_cap")
        if c["layer"] == "A" and self.cal.inside(pd.Timestamp(t, tz="UTC"), c["valid_until"]):
            reasons.append("release_inside_validity")
        if not (math.isfinite(m.atr5_ratio[i]) and cfg["scoring"]["atr_band"][0] <= m.atr5_ratio[i] <= cfg["scoring"]["atr_band"][1]):
            reasons.append("atr_out_of_band")
        # sizing
        eq = self.mtm(t - 60_000_000_000)
        r0 = base_risk(eq, self.deposit, m.atr15_ratio[i], cfg)
        risk = r0 * mult
        if step is None:      # daily cap governs primary/reserve entries only
            day_left = d.start * cfg["breakers"]["daily_loss"] + min(0.0, eq - d.start)
            risk = min(risk, max(day_left, 0) / eq)
        else:                 # recovery answers only to the 8% weekly floor: its stop can never take the week past it
            floor_left = eq - w.start * (1 - self.floor())
            risk = min(risk, max(floor_left, 0) / eq)
        if risk < cfg["sizing"]["min_risk"]:
            reasons.append("risk_budget_exhausted")
        conv = self.conv(c["symbol"], t - 60_000_000_000)
        pv = pip_value_per_lot(c["symbol"], conv, cfg)
        lots, stop_pips, actual, note = size(eq, risk, R / m.pip, pv, cfg, band_mult=mult)
        if note == "stop_rederived":
            R = stop_pips * m.pip
            stop = entry - c["side"] * R
            if R < 2 * spread_px + m.pip:
                reasons.append("rederived_stop_too_tight")
            tp1, tp2, tp2_r = self._targets(c, entry, R)
        entry_rec = {"symbol": c["symbol"], "layer": c["layer"], "side": c["side"], "score": sc, "components": comp,
                     "slot": slot, "mult": mult, "risk_%": round(100 * actual, 3), "lots": lots, "entry": entry,
                     "stop": stop, "tp1": tp1, "tp2": tp2, "sizing_note": note}
        if reasons:
            self._log(t, action="discard", reason=";".join(reasons), **entry_rec)
            return
        # arm
        if slot == "primary": w.primaries += 1
        elif slot == "reserve": w.reserve += 1
        self._pid += 1
        order = {**entry_rec, "id": self._pid, "R": R, "step": step, "conv": conv, "armed": t,
                 "valid_until": c["valid_until"].value if c["layer"] == "A" else t + 60_000_000_000,
                 "sweep_extreme": c["sweep_extreme"], "risk_amt": actual * eq,
                 "magic": cfg["execution"]["magic"][c["layer"]]}
        self.pending.append(order)
        self._log(t, action="armed", reason="", id=self._pid, **entry_rec)

    def _targets(self, c, entry, R):
        ex = self.cfg["exits"]
        tp1 = entry + c["side"] * ex["tp1_r"] * R
        tp2_r = ex["tp2_r"]
        pool = c.get("tp1_pool")
        if ex["pool_can_shorten_tp2"] and pool is not None:
            d = (pool - entry) * c["side"] / R
            if ex["tp1_r"] < d < tp2_r:
                tp2_r = d
        return tp1, entry + c["side"] * tp2_r * R, tp2_r

    def _planned_winner(self, tp2_r):
        ex = self.cfg["exits"]
        return ex["tp1_close"] * ex["tp1_r"] + (1 - ex["tp1_close"]) * tp2_r

    def _release_slot(self, o):
        if o["slot"] == "primary": self.week.primaries -= 1
        elif o["slot"] == "reserve": self.week.reserve -= 1

    # ---------- per-minute processing ----------
    def step_minute(self, t: int, sv: pd.Timestamp):
        cfg = self.cfg
        self._sv = sv
        # pending orders
        for o in list(self.pending):
            m = self.mk[o["symbol"]]
            i = m.at(t)
            if t >= o["valid_until"]:
                self._cancel(o, t, "expired")
                continue
            if i < 0:
                continue
            mx = cfg["invalidation"]["max_spread_major" if m.cls == "major" else "max_spread_cross"]
            ab = []
            if m.spread[i] > mx: ab.append("spread_above_max")
            if math.isfinite(m.spread_med[i]) and m.spread[i] > (1 + cfg["invalidation"]["spread_expansion"]) * m.spread_med[i]:
                ab.append("spread_expansion")
            opn = m.open[i] if o["side"] == -1 else m.ask_open[i]
            if (opn - o["sweep_extreme"]) * -o["side"] > 0 and o["layer"] == "A":
                ab.append("sweep_extreme_violated")
            if self.clock.entry_allowed(sv) is None and not (o["layer"] == "B" and cfg["layer_b"]["window_exempt"]):
                ab.append("outside_window")
            if ab:
                self._cancel(o, t, ";".join(ab))
                continue
            if o["layer"] == "B":
                self._fill(o, t, i, opn)
            elif o["side"] == -1 and m.high[i] >= o["entry"]:
                self._fill(o, t, i, max(m.open[i], o["entry"]))
            elif o["side"] == 1 and m.ask_low[i] <= o["entry"]:
                self._fill(o, t, i, min(m.ask_open[i], o["entry"]))
        # open positions
        for p in list(self.positions):
            m = self.mk[p["symbol"]]
            i = m.at(t)
            if i < 0 or i < p.get("skip_until", -1):
                continue
            self._manage(p, t, i, m)
        ff = cfg["breakers"].get("friday_flatten")
        if ff and sv.weekday() == 4 and (self.positions or self.pending):
            hh, mm = map(int, ff.split(":"))
            if sv.hour * 60 + sv.minute >= hh * 60 + mm:
                self._flatten(t, "friday_gap_guard")
        # equity-based breakers
        if self.positions or self.pending:
            eq = self.mtm(t)
            w, d = self.week, self.day
            if eq <= w.start * (1 - self.guard()) and not w.closed_red:
                w.closed_red = True
                w.fail_reasons.append(f"equity_guard {eq:.2f} <= {w.start * (1 - self.guard()):.2f}")
                self._flatten(t, "equity_guard")
            elif eq >= w.start * (1 + cfg["target_lock"]["flatten"]) and not w.flattened:
                w.flattened = True
                self._flatten(t, "target_30pct")
            elif eq >= w.start * (1 + cfg["target_lock"]["stop_new"]) and not w.locked:
                w.locked = True
                for o in list(self.pending):
                    self._cancel(o, t, "target_lock_25pct")
                self._log(t, action="target_lock", reason="25pct")
            if eq <= d.start * (1 - cfg["breakers"]["daily_loss"]) and not d.loss_hit:
                d.loss_hit = True
                for o in list(self.pending):
                    if o["slot"] != "recovery":
                        self._cancel(o, t, "daily_loss_cap")
                self._log(t, action="daily_loss_cap", reason=f"{eq:.2f}")
            if sv.minute == 0:
                self.curve.append((t, eq))

    def _cancel(self, o, t, why):
        self.pending.remove(o)
        self._release_slot(o)
        self._log(t, symbol=o["symbol"], layer=o["layer"], side=o["side"], action="abort", reason=why, score=o["score"], id=o["id"])

    def _fill(self, o, t, i, price):
        self.pending.remove(o)
        m = self.mk[o["symbol"]]
        slip = (price - o["entry"]) * o["side"] / m.pip   # >0 = worse than expected
        self.slippage.append(slip)
        R = abs(price - o["stop"])
        p = {**o, "entry": price, "R": R, "lots0": o["lots"], "open_time": t, "tp1_done": False, "tp2_done": False,
             "realized": 0.0, "runner_flat_at": None}
        self.positions.append(p)
        self.week.executions += 1
        self.day.traded = True
        if o["step"] == -1:
            self.week_open_recovery = False
        else:
            self.rec.on_entry(o["step"])
        self._log(t, symbol=o["symbol"], layer=o["layer"], side=o["side"], action="fill", reason="",
                  price=price, expected=o["entry"], slippage_pips=round(slip, 2), lots=o["lots"], slot=o["slot"], id=o["id"])
        win = self.cfg["execution"]["slippage_window"]
        if len(self.slippage) >= win and np.mean(self.slippage[-win:]) > self.cfg["execution"]["slippage_flag_pips"]:
            self._log(t, action="slippage_flag", reason=f"{np.mean(self.slippage[-win:]):.2f} pips avg")
        self._manage(p, t, i, m, just_filled=True)

    def _exit_qty(self, p, t, lots, price, why):
        cs = self.cfg["sizing"]["contract_size"]
        pnl = (price - p["entry"]) * p["side"] * lots * cs * p["conv"] - self.cfg["account"]["commission_per_lot_round_turn"] * lots
        p["realized"] += pnl
        p["lots"] = round(p["lots"] - lots, 2)
        self.balance += pnl
        self.day.realized += pnl
        self._log(t, symbol=p["symbol"], layer=p["layer"], side=p["side"], action="exit", reason=why,
                  price=price, lots=lots, pnl=round(pnl, 2), id=p["id"])
        if p["lots"] <= 1e-9:
            self._finish(p, t, why)

    def _finish(self, p, t, why):
        self.positions.remove(p)
        r = p["realized"] / p["risk_amt"] if p["risk_amt"] > 0 else 0.0
        self.week.r_sum += r
        self.week.trades += 1
        rec = {k: p[k] for k in ("symbol", "layer", "side", "slot", "mult", "score", "lots0", "entry", "stop", "risk_amt", "magic")}
        rec.update(open_time=str(pd.Timestamp(p["open_time"], tz="UTC")), close_time=str(pd.Timestamp(t, tz="UTC")),
                   pnl=round(p["realized"], 4), r=round(r, 3), exit_reason=why, week=self.week.key,
                   reached_tp1=bool(p.get("tp1_done")), reached_tp2=bool(p.get("tp2_done")))
        self.closed.append(rec)
        if p["step"] != -1:
            self.rec.on_close((p["symbol"], p["side"]), p["realized"], p["step"])
        if p["layer"] == "A" and p["realized"] > 0:
            self.day.a_winner_closes.append(t)

    def _flatten(self, t, why):
        for o in list(self.pending):
            self._cancel(o, t, why)
        for p in list(self.positions):
            m = self.mk[p["symbol"]]
            i = m.last(t)
            px = m.close[i] if p["side"] == 1 else m.ask_close[i]
            self._exit_qty(p, t, p["lots"], px, why)
        self._log(t, action="flatten", reason=why)

    def _manage(self, p, t, i, m, just_filled=False):
        a = self.cfg["layer_a"]
        s = p["side"]
        # exits for longs at bid, shorts at ask
        lo_x = m.low[i] if s == 1 else m.ask_low[i]
        hi_x = m.high[i] if s == 1 else m.ask_high[i]
        op_x = m.open[i] if s == 1 else m.ask_open[i]
        adverse = lo_x if s == 1 else hi_x
        favour = hi_x if s == 1 else lo_x
        # hedge mode: cut at the trigger and flip (config-switched, not default)
        if self.cfg["recovery"]["mode"] == "hedge" and not p.get("is_hedge") and not p["tp1_done"]:
            trig = p["entry"] - s * self.cfg["recovery"]["hedge_trigger_r"] * p["R"]
            if (adverse - trig) * s <= 0:
                self._exit_qty(p, t, p["lots"], trig, "hedge_cut")
                self._open_hedge(p, t, i, m)
                return
        if (adverse - p["stop"]) * s <= 0:
            px = op_x if (op_x - p["stop"]) * s < 0 else p["stop"]
            px -= s * self.cfg["account"]["stop_slippage_pips"] * m.pip     # stops fill worse
            why = "trail_stop" if p["tp2_done"] else ("breakeven_stop" if p["tp1_done"] else "stop")
            self._exit_qty(p, t, p["lots"], px, why)
            return
        if just_filled:
            return    # inside the fill minute the order of high/low is unknown: no target hits
        ex = self.cfg["exits"]
        def part(frac):
            q = round(math.floor(p["lots0"] * frac / 0.01 + 1e-9) * 0.01, 2)
            return min(max(q, 0.01), p["lots"])
        if not p["tp1_done"] and (favour - p["tp1"]) * s >= 0:
            p["tp1_done"] = True
            self._exit_qty(p, t, part(ex["tp1_close"]), p["tp1"], "tp1")
            if p not in self.positions:
                return
            be = p["entry"] + s * (m.spread[i] * m.pip + ex["be_plus_r"] * p["R"])
            if (be - p["stop"]) * s > 0:
                p["stop"] = be      # a trade that reached TP1 can no longer close at a loss
        if p["tp1_done"] and not p["tp2_done"] and p["tp2"] is not None and (favour - p["tp2"]) * s >= 0:
            p["tp2_done"] = True
            self._exit_qty(p, t, part(ex["tp2_close"]), p["tp2"], "tp2")
            if p not in self.positions:
                return
            if ex["flatten_runner_at_session_end"]:
                close_sv = self.clock.next_window_close(self._sv)
                p["runner_flat_at"] = t + int((close_sv - self._sv).total_seconds() * 1e9)
        if p["tp2_done"]:
            cl = m.close[i] if s == 1 else m.ask_close[i]
            if p["runner_flat_at"] is not None and t + 60_000_000_000 >= p["runner_flat_at"]:
                self._exit_qty(p, t, p["lots"], cl, "session_end")
                return
            trail = cl - s * ex["trail_atr_mult"] * m.atr5[i]
            if (trail - p["stop"]) * s > 0:
                p["stop"] = trail

    def _open_hedge(self, p, t, i, m):
        if i + 1 >= len(m.t):
            return
        s = -p["side"]
        price = m.ask_close[i] if s == 1 else m.close[i]
        eq = self.mtm(t)
        conv = self.conv(p["symbol"], t)
        pv = pip_value_per_lot(p["symbol"], conv, self.cfg)
        r0 = base_risk(eq, self.deposit, m.atr15_ratio[i], self.cfg)
        lots, stop_pips, actual, _ = size(eq, r0, p["R"] / m.pip, pv, self.cfg)
        R = stop_pips * m.pip
        self._pid += 1
        h = {"id": self._pid, "symbol": p["symbol"], "layer": p["layer"], "side": s, "score": p["score"], "slot": "hedge",
             "mult": 1.0, "step": None, "lots": lots, "lots0": lots, "entry": price, "stop": price - s * R, "R": R,
             "tp1": price + s * self.cfg["exits"]["tp1_r"] * R, "tp2": price + s * self.cfg["exits"]["tp2_r"] * R,
             "conv": conv, "risk_amt": actual * eq, "open_time": t, "tp1_done": False, "tp2_done": False, "runner_flat_at": None,
             "realized": 0.0, "is_hedge": True, "magic": p["magic"], "skip_until": i + 1}
        self.positions.append(h)
        self.week.executions += 1
        self._log(t, symbol=p["symbol"], layer=p["layer"], side=s, action="hedge_open", reason="", price=price, lots=lots)
