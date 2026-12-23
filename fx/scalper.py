"""Trend-only session scalper (EURUSD, XAUUSD) on 1-minute bid/ask data.

Rules (fx/scalper.json): read the H1 trend before each entry; trade only with it; no trades
when the market is ranging; M5 pullback entries; small ATR take-profit and stop; up to 15
trades a session, one open at a time; stop the session at +10% (profit lock) or -6%; stop the
day at -10%; skip minutes around scheduled US news.

Honesty rules: decisions use completed bars only; fills at the real bid/ask of the data; a
minute that touches both stop and target counts as a stop; stops slip 0.3 pip; commission is
charged per lot.

    python -m fx.scalper [start] [end]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from .backtest import cached_m1
from .instruments import contract_size, pip_size

ROOT = Path(__file__).parent
CFG = json.loads((ROOT / "scalper.json").read_text())
OUT = ROOT / "reports" / "scalper"


def ema(x: pd.Series, n: int) -> pd.Series:
    return x.ewm(span=n, adjust=False).mean()


def wilder(x: pd.Series, n: int) -> pd.Series:
    return x.ewm(alpha=1 / n, adjust=False).mean()


def bars(m1: pd.DataFrame, tf: str) -> pd.DataFrame:
    """Bid OHLC bars labelled at their END time, so a bar is only used once it is complete."""
    b = m1.resample(tf, label="right", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
    return b


def adx(b: pd.DataFrame, n: int) -> pd.Series:
    up, dn = b.high.diff(), -b.low.diff()
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    ndm = np.where((dn > up) & (dn > 0), dn, 0.0)
    pc = b.close.shift()
    tr = pd.concat([b.high - b.low, (b.high - pc).abs(), (b.low - pc).abs()], axis=1).max(axis=1)
    atr = wilder(tr, n)
    pdi = 100 * wilder(pd.Series(pdm, index=b.index), n) / atr
    ndi = 100 * wilder(pd.Series(ndm, index=b.index), n) / atr
    dx = 100 * (pdi - ndi).abs() / (pdi + ndi).replace(0, np.nan)
    return wilder(dx.fillna(0), n)


def server_time(idx: pd.DatetimeIndex) -> pd.DatetimeIndex:
    return idx.tz_convert("America/New_York").tz_localize(None) + pd.Timedelta(hours=CFG["server_offset_hours"])


def signals(sym: str, m1: pd.DataFrame) -> pd.DataFrame:
    t, e = CFG["trend"], CFG["entry"]
    h = bars(m1, t["tf"])
    trend = np.where((ema(h.close, t["ema_fast"]) > ema(h.close, t["ema_slow"])) & (h.close > ema(h.close, t["ema_fast"])), 1,
             np.where((ema(h.close, t["ema_fast"]) < ema(h.close, t["ema_slow"])) & (h.close < ema(h.close, t["ema_fast"])), -1, 0))
    trend = pd.Series(trend, index=h.index).where(adx(h, t["adx_period"]) >= t["adx_min"], 0)

    b = bars(m1, e["tf"])
    e20 = ema(b.close, e["ema"])
    d = b.close.diff()
    rs = wilder(d.clip(lower=0), e["rsi_period"]) / wilder((-d).clip(lower=0), e["rsi_period"]).replace(0, np.nan)
    rsi = 100 - 100 / (1 + rs)
    pc = b.close.shift()
    atr = wilder(pd.concat([b.high - b.low, (b.high - pc).abs(), (b.low - pc).abs()], axis=1).max(axis=1), e["atr_period"])
    tr_at = trend.reindex(b.index, method="ffill").fillna(0)          # last COMPLETED H1 bar at each M5 close
    long_ = (tr_at == 1) & (b.low <= e20) & (b.close > e20) & (rsi > 50)
    short = (tr_at == -1) & (b.high >= e20) & (b.close < e20) & (rsi < 50)
    s = pd.DataFrame({"side": np.where(long_, 1, np.where(short, -1, 0)), "atr": atr}, index=b.index)
    s = s[s.side != 0].dropna()
    s["symbol"] = sym
    return s


def session_of(sv: pd.Timestamp):
    m = sv.hour * 60 + sv.minute
    for name, (a, b) in CFG["sessions"].items():
        ha, ma = map(int, a.split(":")); hb, mb = map(int, b.split(":"))
        if ha * 60 + ma <= m < hb * 60 + mb:
            return name, pd.Timestamp(sv.date()) + pd.Timedelta(minutes=hb * 60 + mb)
    return None, None


def in_news(t_utc: pd.Timestamp) -> bool:
    ny = t_utc.tz_convert("America/New_York")
    m = ny.hour * 60 + ny.minute
    for x in CFG["news_blackout_ny"]:
        hh, mm = map(int, x.split(":"))
        if abs(m - (hh * 60 + mm)) <= CFG["news_blackout_min"]:
            return True
    return False


def run(data: dict, risk: float, start_cap: float):
    ex, lim, cost = CFG["exit"], CFG["limits"], CFG["costs"]
    arr = {}
    for s, m in data.items():
        arr[s] = dict(t=m.index.as_unit("ns").asi8, bo=m.open.values, bh=m.high.values, bl=m.low.values, bc=m.close.values,
                      ao=m.ask_open.values, ah=m.ask_high.values, al=m.ask_low.values, ac=m.ask_close.values,
                      spread=(m.ask_close - m.close).values, med=(m.ask_close - m.close).rolling(60, min_periods=10).median().shift().values)
    sig = pd.concat([signals(s, m) for s, m in data.items()]).sort_index()
    eq = start_cap
    busy_until = 0
    sess = {}                          # (date, session) -> [start_eq, pnl, trades, stopped]
    day = {}                           # date -> [start_eq, pnl]
    trades = []
    for T, row in sig.iterrows():
        sym, side, atr = row.symbol, int(row.side), float(row.atr)
        a = arr[sym]
        ti = T.value
        if ti < busy_until:
            continue
        sv = server_time(pd.DatetimeIndex([T]))[0]
        if sv.weekday() >= 5:
            continue
        name, s_end = session_of(sv)
        if name is None or (sv.weekday() == 4 and name != CFG["friday_last_session"]) or in_news(T):
            continue
        i = int(np.searchsorted(a["t"], ti))
        if i >= len(a["t"]) or a["t"][i] - ti > 120_000_000_000:          # no data right after the bar
            continue
        if np.isfinite(a["med"][i]) and a["spread"][i] > 3 * a["med"][i]:  # spread spike
            continue
        dk = sv.date()
        sk = (dk, name)
        st = sess.setdefault(sk, [eq, 0.0, 0, False])
        dy = day.setdefault(dk, [eq, 0.0])
        if st[3] or st[2] >= lim["max_trades_session"] or dy[1] <= -lim["daily_loss_stop"] * dy[0]:
            continue
        # sizing
        cs = contract_size(sym, {"sizing": {"contract_size": 100000}})
        sl_d, tp_d = ex["sl_atr"] * atr, ex["tp_atr"] * atr
        per_lot = sl_d * cs + cost["commission_per_lot"] + cost["stop_slippage_pips"] * pip_size(sym) * cs
        lots = np.floor(eq * risk / per_lot / CFG["lot_step"]) * CFG["lot_step"]
        if lots < CFG["min_lot"]:
            if CFG["min_lot"] * per_lot > 2 * eq * risk:
                continue
            lots = CFG["min_lot"]
        entry = a["ao"][i] if side == 1 else a["bo"][i]
        sl, tp = entry - side * sl_d, entry + side * tp_d
        end_ns = min(ti + ex["max_minutes"] * 60_000_000_000,
                     pd.Timestamp(s_end - pd.Timedelta(hours=CFG["server_offset_hours"])).tz_localize("America/New_York").tz_convert("UTC").value)
        j_end = int(np.searchsorted(a["t"], end_ns))
        j_end = max(min(j_end, len(a["t"]) - 1), i)
        if side == 1:
            lo, hi, op, cl = a["bl"][i:j_end + 1], a["bh"][i:j_end + 1], a["bo"][i:j_end + 1], a["bc"]
            hit_sl, hit_tp = lo <= sl, hi >= tp
        else:
            lo, hi, op, cl = a["al"][i:j_end + 1], a["ah"][i:j_end + 1], a["ao"][i:j_end + 1], a["ac"]
            hit_sl, hit_tp = hi >= sl, lo <= tp
        k_sl = int(np.argmax(hit_sl)) if hit_sl.any() else None
        k_tp = int(np.argmax(hit_tp)) if hit_tp.any() else None
        slip = cost["stop_slippage_pips"] * pip_size(sym)
        if k_sl is not None and (k_tp is None or k_sl <= k_tp):
            k = k_sl
            gap = (op[k] - sl) * side < 0                                   # opened beyond the stop
            px = (op[k] if gap else sl) - side * slip
            why = "stop"
        elif k_tp is not None:
            k, px, why = k_tp, tp, "target"
        else:
            k, px, why = j_end - i, cl[j_end], "time"
        pnl = (px - entry) * side * lots * cs - cost["commission_per_lot"] * lots
        eq += pnl
        st[1] += pnl; st[2] += 1; dy[1] += pnl
        if st[1] >= lim["session_profit_lock"] * st[0] or st[1] <= -lim["session_loss_stop"] * st[0]:
            st[3] = True
        busy_until = a["t"][i + k] + 60_000_000_000
        trades.append(dict(time=T, symbol=sym, side=side, lots=lots, entry=entry, exit=px, why=why, pnl=pnl, equity=eq,
                           session=f"{dk} {name}", r=pnl / (eq - pnl) / risk if eq - pnl > 0 else 0))
        if eq <= start_cap * 0.05:                                         # account effectively blown
            break
    return pd.DataFrame(trades)


def monthly(tr: pd.DataFrame, start_cap: float) -> pd.DataFrame:
    if not len(tr):
        return pd.DataFrame()
    e = tr.set_index("time").equity
    me = e.resample("ME").last().ffill()
    prev = me.shift(1).fillna(start_cap)
    return pd.DataFrame({"start": prev, "end": me, "return_%": 100 * (me / prev - 1)})


def stats(tr: pd.DataFrame, start_cap: float) -> dict:
    if not len(tr):
        return {"trades": 0}
    mo = monthly(tr, start_cap)["return_%"]
    eq = pd.concat([pd.Series([start_cap]), tr.equity])
    dd = (eq / eq.cummax() - 1).min() * 100
    sess = tr.groupby("session").pnl.sum()
    return {"trades": len(tr), "trades_per_session": round(tr.groupby("session").size().mean(), 1),
            "win_rate_%": round(100 * (tr.pnl > 0).mean(), 1),
            "avg_win_$": round(tr.pnl[tr.pnl > 0].mean(), 2), "avg_loss_$": round(tr.pnl[tr.pnl <= 0].mean(), 2),
            "profit_factor": round(tr.pnl[tr.pnl > 0].sum() / max(-tr.pnl[tr.pnl <= 0].sum(), 1e-9), 2),
            "green_sessions_%": round(100 * (sess > 0).mean(), 1),
            "months": len(mo),
            "month_p10_%": round(mo.quantile(.1), 1), "month_p25_%": round(mo.quantile(.25), 1),
            "month_median_%": round(mo.median(), 1), "month_p75_%": round(mo.quantile(.75), 1),
            "month_p90_%": round(mo.quantile(.9), 1),
            "worst_month_%": round(mo.min(), 1), "best_month_%": round(mo.max(), 1),
            "losing_months_%": round(100 * (mo < 0).mean(), 1),
            "months_at_+60%_%": round(100 * (mo >= 60).mean(), 1),
            "max_drawdown_%": round(dd, 1),
            "end_equity": round(tr.equity.iloc[-1], 2),
            "blown": bool(tr.equity.iloc[-1] <= start_cap * 0.05),
            "by_symbol_pnl_$": tr.groupby("symbol").pnl.sum().round(2).to_dict()}


def main():
    global CFG
    a = [x for x in sys.argv[1:] if not x.startswith("--")]
    start, end = (a + ["2023-12-01", "2026-12-19"])[:2] if a else ("2023-12-01", "2026-12-19")
    base = json.loads(json.dumps(CFG))
    data = {s: cached_m1(s, start, end) for s in base["symbols"]}
    data = {s: m for s, m in data.items() if len(m)}
    cut = pd.Timestamp(end, tz="UTC") - pd.Timedelta(days=365)
    cap = base["start_capital"]
    first_d = {s: m[m.index < cut] for s, m in data.items()}
    last_d = {s: m[m.index >= cut] for s, m in data.items()}
    rep = {"period": [start, end], "symbols": list(data), "unseen_from": str(cut.date()), "variants": {}}
    for name, v in base["variants"].items():
        if name.startswith("_"):
            continue
        CFG = json.loads(json.dumps(base))
        CFG["exit"].update(tp_atr=v["tp_atr"], sl_atr=v["sl_atr"]); CFG["trend"]["adx_min"] = v["adx_min"]; CFG["entry"]["tf"] = v["tf"]
        rep["variants"][name] = {}
        for mode, risk in base["modes"].items():
            rep["variants"][name][mode] = {"first_2_years": stats(run(first_d, risk, cap), cap),
                                           "last_12_months_unseen": stats(run(last_d, risk, cap), cap)}
        print(name, {m: (r["first_2_years"].get("end_equity"), r["last_12_months_unseen"].get("end_equity"))
                     for m, r in rep["variants"][name].items()}, flush=True)
    pick = max(rep["variants"], key=lambda k: rep["variants"][k]["steady"]["first_2_years"].get("end_equity", 0))
    rep["picked_on_first_2_years"] = pick
    v = base["variants"][pick]
    CFG = json.loads(json.dumps(base))
    CFG["exit"].update(tp_atr=v["tp_atr"], sl_atr=v["sl_atr"]); CFG["trend"]["adx_min"] = v["adx_min"]; CFG["entry"]["tf"] = v["tf"]
    OUT.mkdir(parents=True, exist_ok=True)
    for mode, risk in base["modes"].items():
        tr = run(last_d, risk, cap)
        tr.to_csv(OUT / f"trades_unseen_{mode}.csv", index=False)
        monthly(tr, cap).to_csv(OUT / f"monthly_unseen_{mode}.csv")
    (OUT / "scalper.json").write_text(json.dumps(rep, indent=1, default=str))
    L = [f"# Trend scalper test ({', '.join(rep['symbols'])}), $100 start", "",
         f"Picked on the first 2 years: **{pick}**. Unseen test: last 12 months from {rep['unseen_from']}.", "",
         "| Variant | Mode | 2y end $ | Unseen end $ | Unseen median month | Losing months | Months +60% | Worst month | Max DD | PF |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for n, r in rep["variants"].items():
        for mode, x in r.items():
            u, f = x["last_12_months_unseen"], x["first_2_years"]
            L.append(f"| {n}{' (picked)' if n == pick else ''} | {mode} | {f.get('end_equity')} | {u.get('end_equity')} | {u.get('month_median_%')}% | "
                     f"{u.get('losing_months_%')}% | {u.get('months_at_+60%_%')}% | {u.get('worst_month_%')}% | {u.get('max_drawdown_%')}% | {u.get('profit_factor')} |")
    (OUT / "SUMMARY.md").write_text("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
