"""Strategy research: many indicator strategies x timeframes x instruments, net of real costs.

Each strategy gives a position in {-1, 0, +1} decided at a bar's close and held over the next
bar. P&L is close-to-close; every change of position pays half the real spread at that bar
plus half the commission plus slippage. Selection uses ONLY the first 24 months; the last
12 months are the unseen test. Survivors are combined with equal risk and sized by volatility.

    python -m fx.research [start] [end]
"""
from __future__ import annotations

import json
import sys
from itertools import product
from pathlib import Path

import numpy as np
import pandas as pd

from .backtest import cached_m1
from .instruments import contract_size, pip_size

OUT = Path(__file__).parent / "reports" / "research"
SYMBOLS = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "EURGBP", "GBPJPY", "XAUUSD", "XAGUSD"]
TFS = ["15min", "1h", "4h"]
COMMISSION = 7.0          # $ per lot round turn
SLIP_PIPS = 0.1           # per side


# ---------------------------------------------------------------- indicators
def ema(x, n): return x.ewm(span=n, adjust=False).mean()
def wilder(x, n): return x.ewm(alpha=1 / n, adjust=False).mean()


def rsi(c, n):
    d = c.diff()
    rs = wilder(d.clip(lower=0), n) / wilder((-d).clip(lower=0), n).replace(0, np.nan)
    return 100 - 100 / (1 + rs)


def hold(entry_long, exit_long, entry_short, exit_short) -> pd.Series:
    """State machine: enter on signal, stay until the exit signal."""
    el, xl, es, xs = (s.fillna(False).values for s in (entry_long, exit_long, entry_short, exit_short))
    pos = np.zeros(len(el)); p = 0
    for i in range(len(el)):
        if p == 1 and xl[i]: p = 0
        elif p == -1 and xs[i]: p = 0
        if p == 0:
            if el[i]: p = 1
            elif es[i]: p = -1
        pos[i] = p
    return pd.Series(pos, index=entry_long.index)


# ---------------------------------------------------------------- strategies
def strategies(b: pd.DataFrame, tf: str):
    c, h, l = b.close, b.high, b.low
    out = {}
    for f, s in [(10, 30), (20, 50), (50, 200)]:
        out[f"ema_cross_{f}_{s}"] = np.sign(ema(c, f) - ema(c, s))
    m = ema(c, 12) - ema(c, 26)
    out["macd_signal"] = np.sign(m - ema(m, 9))
    out["macd_zero"] = np.sign(m)
    for n, k in [(20, 2.0), (20, 2.5)]:
        mid = c.rolling(n).mean(); sd = c.rolling(n).std()
        up, lo = mid + k * sd, mid - k * sd
        out[f"boll_revert_{n}_{k}"] = hold(c < lo, c >= mid, c > up, c <= mid)
        out[f"boll_break_{n}_{k}"] = hold(c > up, c < mid, c < lo, c > mid)
    for n, a, z in [(14, 30, 70), (2, 10, 90)]:
        r = rsi(c, n)
        out[f"rsi_revert_{n}_{a}"] = hold(r < a, r > 50, r > z, r < 50)
    r2 = rsi(c, 2); trend = c > ema(c, 200)
    out["rsi2_trend_pullback"] = hold(trend & (r2 < 10), r2 > 70, ~trend & (r2 > 90), r2 < 30)
    for n, x in [(20, 10), (55, 20)]:
        hh, ll = h.rolling(n).max().shift(), l.rolling(n).min().shift()
        xh, xl = h.rolling(x).max().shift(), l.rolling(x).min().shift()
        out[f"donchian_{n}_{x}"] = hold(c > hh, c < xl, c < ll, c > xh)
    for n in (24, 120):
        out[f"momentum_{n}"] = np.sign(c - c.shift(n))
    adxf = _adx(b, 14)
    out["ema_cross_20_50_adx25"] = np.sign(ema(c, 20) - ema(c, 50)).where(adxf > 25, 0)
    if tf == "15min":
        out["london_orb"] = _orb(b)
    return {k: pd.Series(v, index=b.index).fillna(0).clip(-1, 1) for k, v in out.items()}


def _adx(b, n):
    up, dn = b.high.diff(), -b.low.diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=b.index)
    ndm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=b.index)
    pc = b.close.shift()
    tr = pd.concat([b.high - b.low, (b.high - pc).abs(), (b.low - pc).abs()], axis=1).max(axis=1)
    atr = wilder(tr, n)
    pdi, ndi = 100 * wilder(pdm, n) / atr, 100 * wilder(ndm, n) / atr
    return wilder((100 * (pdi - ndi).abs() / (pdi + ndi).replace(0, np.nan)).fillna(0), n)


def _orb(b):
    """London opening-range breakout: range of 07:00-08:00 server, trade the break, flat at 16:00 server."""
    sv = b.index.tz_convert("America/New_York").tz_localize(None) + pd.Timedelta(hours=7)
    hrs = sv.hour + sv.minute / 60
    day = pd.Series(sv.date, index=b.index)
    in_rng = (hrs > 7) & (hrs <= 8)                       # bars labelled by end time
    rh = b.high.where(in_rng).groupby(day).transform("max")
    rl = b.low.where(in_rng).groupby(day).transform("min")
    active = (hrs > 8) & (hrs <= 16)
    sig = pd.Series(np.where(b.close > rh, 1, np.where(b.close < rl, -1, np.nan)), index=b.index).where(active)
    pos = sig.groupby(day).ffill().where(active, 0).fillna(0)
    return pos


# ---------------------------------------------------------------- evaluation
def bars(m1, tf):
    b = m1.resample(tf, label="right", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "ask_close": "last"}).dropna()
    b["spread"] = (b.ask_close - b.close).clip(lower=0)
    return b


def evaluate(sym, b, pos):
    r = b.close.pct_change().fillna(0)
    cost_px = b.spread / 2 + COMMISSION / contract_size(sym, {"sizing": {"contract_size": 100000}}) / 2 + SLIP_PIPS * pip_size(sym)
    cost = (pos.diff().abs().fillna(pos.abs())) * cost_px / b.close
    return pos.shift().fillna(0) * r - cost            # fractional return per unit of notional


def sharpe(x, per_year):
    s = x.std()
    return float(x.mean() / s * np.sqrt(per_year)) if s > 0 else 0.0


PER_YEAR = {"15min": 252 * 96, "1h": 252 * 24, "4h": 252 * 6}


def main():
    a = [x for x in sys.argv[1:] if not x.startswith("--")]
    start, end = (a + ["2023-12-01", "2026-12-19"])[:2] if a else ("2023-12-01", "2026-12-19")
    cut = pd.Timestamp(end, tz="UTC") - pd.Timedelta(days=365)
    rows, daily = [], {}
    for sym in SYMBOLS:
        m1 = cached_m1(sym, start, end)
        if not len(m1):
            continue
        for tf in TFS:
            b = bars(m1, tf)
            for name, pos in strategies(b, tf).items():
                pnl = evaluate(sym, b, pos)
                tr, te = pnl[pnl.index < cut], pnl[pnl.index >= cut]
                turns = pos.diff().abs().fillna(0)
                key = f"{sym}|{tf}|{name}"
                rows.append(dict(key=key, symbol=sym, tf=tf, strategy=name,
                                 train_sharpe=round(sharpe(tr, PER_YEAR[tf]), 2), test_sharpe=round(sharpe(te, PER_YEAR[tf]), 2),
                                 train_ret_unlev_=round(100 * tr.sum(), 2), test_ret_unlev_=round(100 * te.sum(), 2),
                                 trades_per_week=round(turns.sum() / 2 / ((b.index[-1] - b.index[0]).days / 7), 1)))
                daily[key] = pnl.resample("1D").sum()
            print(sym, tf, "done", flush=True)
    res = pd.DataFrame(rows).sort_values("train_sharpe", ascending=False)
    OUT.mkdir(parents=True, exist_ok=True)
    res.to_csv(OUT / "all_strategies.csv", index=False)

    # Selection on TRAIN ONLY
    sel = res[res.train_sharpe >= 0.8].key.tolist()
    D = pd.DataFrame(daily).fillna(0)
    D = D[D.index.dayofweek < 5]
    rep = {"tested": len(res), "selected_on_train": len(sel),
           "positive_test_among_selected": int((res.set_index("key").loc[sel].test_sharpe > 0).sum()) if sel else 0,
           "positive_test_among_all": int((res.test_sharpe > 0).sum()),
           "train_test_rank_corr": round(res.train_sharpe.corr(res.test_sharpe, method="spearman"), 3)}
    if sel:
        # equal risk: each component scaled to the same train volatility
        vol = D.loc[D.index < cut, sel].std()
        W = (1 / vol.replace(0, np.nan)).fillna(0) / len(sel)
        port = (D[sel] * W).sum(axis=1)
        tr, te = port[port.index < cut], port[port.index >= cut]
        rep["portfolio_train_sharpe"] = round(sharpe(tr, 252), 2)
        rep["portfolio_test_sharpe"] = round(sharpe(te, 252), 2)
        # leverage so the TRAIN worst month is -X%; report test months at each level
        lev_tab = {}
        for target_dd in (0.10, 0.20, 0.30):
            mo_tr = tr.resample("ME").sum()
            k = target_dd / max(-mo_tr.min(), 1e-9)
            eq = (1 + k * te).cumprod()
            mo = eq.resample("ME").last() / eq.resample("ME").last().shift(1).fillna(1) - 1
            dd = (eq / eq.cummax() - 1).min()
            gross_lev = float((k * (W * 1).sum()))
            lev_tab[f"train_worst_month_{int(target_dd*100)}%"] = {
                "test_months": len(mo), "test_median_month_%": round(100 * mo.median(), 1),
                "test_p10_month_%": round(100 * mo.quantile(.1), 1), "test_p90_month_%": round(100 * mo.quantile(.9), 1),
                "test_worst_month_%": round(100 * mo.min(), 1), "test_best_month_%": round(100 * mo.max(), 1),
                "test_losing_months_%": round(100 * (mo < 0).mean(), 1), "test_months_+60%": int((mo >= .6).sum()),
                "test_12m_return_%": round(100 * (eq.iloc[-1] - 1), 1), "test_max_dd_%": round(100 * dd, 1),
                "$100_after_12m": round(100 * eq.iloc[-1], 2), "avg_notional_leverage": round(gross_lev, 1)}
        rep["sizing"] = lev_tab
        rep["selected"] = res.set_index("key").loc[sel][["train_sharpe", "test_sharpe", "trades_per_week"]].reset_index().to_dict(orient="records")
    (OUT / "research.json").write_text(json.dumps(rep, indent=1, default=str))
    top = res.head(25)[["key", "train_sharpe", "test_sharpe", "trades_per_week"]]
    L = ["# Strategy research (net of costs)", "",
         f"Tested {rep['tested']} strategy/timeframe/instrument combinations. Chosen on the first 2 years, judged on the last 12 months from {cut.date()}.", "",
         f"- Selected on training (Sharpe ≥ 0.8): {rep['selected_on_train']}; of those positive in the unseen year: {rep['positive_test_among_selected']}",
         f"- All combinations positive in the unseen year: {rep['positive_test_among_all']} of {rep['tested']}",
         f"- Does training rank predict the unseen year? rank correlation {rep['train_test_rank_corr']}", ""]
    if sel:
        L += [f"- Combined portfolio Sharpe: training {rep['portfolio_train_sharpe']}, unseen {rep['portfolio_test_sharpe']}", "",
              "| Sized so training worst month = | Unseen median month | p10 | p90 | Worst month | Losing months | +60% months | 12 months | Max DD | $100 → |",
              "|---|---|---|---|---|---|---|---|---|---|"]
        for k, v in rep["sizing"].items():
            L.append(f"| {k.split('_')[-1]} | {v['test_median_month_%']}% | {v['test_p10_month_%']}% | {v['test_p90_month_%']}% | {v['test_worst_month_%']}% | "
                     f"{v['test_losing_months_%']}% | {v['test_months_+60%']} | {v['test_12m_return_%']}% | {v['test_max_dd_%']}% | ${v['$100_after_12m']} |")
    L += ["", "## Top 25 by training Sharpe", "", "| Combination | Train Sharpe | Unseen Sharpe | Trades/week |", "|---|---|---|---|"]
    L += [f"| {r.key} | {r.train_sharpe} | {r.test_sharpe} | {r.trades_per_week} |" for r in top.itertuples()]
    (OUT / "SUMMARY.md").write_text("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
