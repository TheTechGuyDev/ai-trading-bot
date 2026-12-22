"""Backtest + walk-forward + capital-invariance check + acceptance gate (contract S11).

  python -m fx.backtest                  # full report on all cached data
  python -m fx.backtest --symbols EURUSD # subset
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from . import news, sweep
from .clock import SessionClock
from .data import CACHE, load_m1
from .engine import Engine, Market
from .structure import add_atr, h1_bias, order_blocks

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "reports"


def load_cfg() -> dict:
    return json.loads((ROOT / "config.json").read_text())


def cached_m1(symbol: str, start: str, end: str) -> pd.DataFrame:
    files = sorted((CACHE / symbol).glob("*.parquet"))
    files = [f for f in files if start <= f.stem < end]
    parts = [pd.read_parquet(f) for f in files]
    parts = [p for p in parts if len(p)]
    if not parts:
        return pd.DataFrame()
    df = pd.concat(parts).sort_index()
    df.index = df.index.as_unit("ns")
    return df


def context(symbol: str, m1: pd.DataFrame, cfg: dict):
    """Higher-timeframe context from minute bars. Every series is indexed by the time its
    value becomes KNOWN (bar close), so mapping it onto minutes never looks ahead."""
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    m5 = m1.resample("5min", label="left", closed="left").agg(agg).dropna()
    m15 = m1.resample("15min", label="left", closed="left").agg(agg).dropna()
    h1 = m1.resample("1h", label="left", closed="left").agg(agg).dropna()
    # only completed higher-timeframe bars
    last = m1.index[-1] + pd.Timedelta(minutes=1)
    m5 = m5[m5.index + pd.Timedelta("5min") <= last]
    m15 = m15[m15.index + pd.Timedelta("15min") <= last]
    h1 = h1[h1.index + pd.Timedelta("1h") <= last]
    s = cfg["scoring"]
    add_atr(m5, s["atr_period"], s["atr_mean_period"])
    add_atr(m15, s["atr_period"], s["atr_mean_period"])
    h1b = h1_bias(h1, cfg["layer_a"]["h1_structure_bars"])
    obs = order_blocks(m15, cfg["layer_a"]["ob_min_body"])
    def known(series: pd.Series, bar: str) -> pd.Series:
        k = series.copy()
        k.index = k.index + pd.Timedelta(bar)
        return k
    series = {"atr5": known(m5.atr, "5min"), "atr5_ratio": known(m5.atr_ratio, "5min"),
              "atr15_ratio": known(m15.atr_ratio, "15min"), "h1": h1b}
    return series, m5, m15, obs, h1b


def market_from(symbol: str, m1: pd.DataFrame, series: dict, m15, obs, cfg: dict) -> Market:
    ctx = {k: v.reindex(m1.index, method="ffill").to_numpy() for k, v in series.items()}
    ctx["h1"] = np.nan_to_num(ctx["h1"], nan=0.0)
    ctx["m15"], ctx["obs"] = m15, obs
    return Market(symbol, m1, ctx, cfg)


def build(symbol: str, m1: pd.DataFrame, cfg: dict, clock: SessionClock):
    series, m5, m15, obs, h1b = context(symbol, m1, cfg)
    sv5 = clock.server(m5.index)
    cands = sweep.detect(symbol, m5, sv5, m15, obs, h1b, clock, cfg)
    return market_from(symbol, m1, series, m15, obs, cfg), cands


def backtest_calendar(cfg: dict, data: dict) -> "news.Calendar":
    """SUBSTITUTE calendar for backtests only (see config calendar.backtest_source)."""
    ref = cfg["layer_b"]["detect_symbol"]
    if ref in data:
        return news.Calendar.detect_from_prices(data[ref], cfg)
    ref_data = cached_m1(ref, str(min(d.index[0] for d in data.values()).date()),
                         str((max(d.index[-1] for d in data.values()) + pd.Timedelta(days=1)).date()))
    return news.Calendar.detect_from_prices(ref_data, cfg) if len(ref_data) else news.Calendar([])


def run(cfg: dict, data: dict[str, pd.DataFrame], deposit: float, start=None, end=None, cal=None):
    clock = SessionClock(cfg)
    markets, cands = {}, []
    cal = cal if cal is not None else backtest_calendar(cfg, data)
    for sym, m1 in data.items():
        mk, cs = build(sym, m1, cfg, clock)
        markets[sym] = mk
        cands += cs + news.detect(sym, m1, cal, cfg)
    def utc(x):
        x = pd.Timestamp(x)
        return x.tz_localize("UTC") if x.tzinfo is None else x.tz_convert("UTC")
    t0 = utc(start) if start is not None else None
    t1 = utc(end) if end is not None else None
    cands = [c for c in cands if (t0 is None or c["time"] >= t0) and (t1 is None or c["time"] < t1)]
    cands.sort(key=lambda c: (c["time"], -1))
    eng = Engine(cfg, markets, cal, deposit)
    times = np.unique(np.concatenate([m.t for m in markets.values()]))
    if t0 is not None: times = times[times >= t0.value]
    if t1 is not None: times = times[times < t1.value]
    k, ci = 0, 0
    tz = cfg["server_time"]["anchor_tz"]
    off = pd.Timedelta(hours=cfg["server_time"]["offset_hours"])
    while k < len(times):
        t = int(times[k])
        sv = eng.roll(t)
        while ci < len(cands) and cands[ci]["time"].value <= t:
            # the candidate is acted on in this minute; B enters at the next minute's open
            c = cands[ci]
            ci += 1
            if c["symbol"] in markets and markets[c["symbol"]].last(t) >= 0:
                eng.consider(c, t, sv)
        eng.step_minute(t, sv)
        if not eng.positions and not eng.pending:
            # idle: jump to the next candidate, rolling day/week on the way
            nxt = cands[ci]["time"].value if ci < len(cands) else None
            if nxt is None:
                break
            k2 = int(np.searchsorted(times, nxt))
            # roll at least once per day while jumping so the weekly snapshots stay complete
            day = 86_400_000_000_000
            while k < k2:
                k = min(k2, int(np.searchsorted(times, t + day)))
                if k < len(times):
                    t = int(times[k])
                    sv = eng.roll(t)
            continue
        k += 1
    if eng.week is not None:
        eng._close_week(int(times[-1]))
    return eng


def metrics(eng: Engine, deposit: float) -> dict:
    tr = pd.DataFrame(eng.closed)
    wk = pd.DataFrame(eng.weeks)
    wk = wk[(wk.executions > 0) | (wk["return_%"] != 0)] if len(wk) else wk   # weeks with entries or open-trade P&L
    curve = pd.Series([e for _, e in eng.curve] + [eng.balance])
    peak = np.maximum.accumulate(np.r_[deposit, curve.to_numpy()])
    mdd = float(((np.r_[deposit, curve.to_numpy()]) / peak - 1).min())
    def block(t: pd.DataFrame) -> dict:
        if not len(t):
            return {"trades": 0}
        wins, losses = t[t.pnl > 0], t[t.pnl <= 0]
        streak = best = 0
        for p in t.pnl:
            streak = streak + 1 if p <= 0 else 0
            best = max(best, streak)
        return {"trades": len(t), "win_rate_%": round(100 * len(wins) / len(t), 1),
                "losers_%": round(100 * (t.pnl < 0).mean(), 1),
                "tp1_rate_%": round(100 * t.reached_tp1.mean(), 1) if "reached_tp1" in t else None,
                "tp2_rate_%": round(100 * t.reached_tp2.mean(), 1) if "reached_tp2" in t else None,
                "profit_factor": round(wins.pnl.sum() / -losses.pnl.sum(), 2) if losses.pnl.sum() < 0 else float("inf"),
                "avg_R": round(t.r.mean(), 2), "longest_losing_streak": best, "net_pnl": round(t.pnl.sum(), 2)}
    out = {"deposit": deposit, "final_equity": round(eng.balance, 2), "total_return_%": round(100 * (eng.balance / deposit - 1), 2),
           "max_drawdown_%": round(100 * mdd, 2), **block(tr)}
    if len(wk):
        r = wk["return_%"]
        red = 0; best_red = 0
        for g in wk.green:
            red = red + 1 if not g else 0
            best_red = max(best_red, red)
        out.update({"weeks_traded": len(wk), "green_weeks_%": round(100 * wk.green.mean(), 1),
                    "avg_trades_per_week": round(wk.executions.mean(), 2), "longest_red_week_streak": best_red,
                    "worst_week_%": round(r.min(), 2), "best_week_%": round(r.max(), 2), "median_week_%": round(r.median(), 2),
                    "mean_week_%": round(r.mean(), 2),
                    "weeks_below_-8%": int((r < -8).sum()),
                    "weeks_hitting_25%": int((r >= 25).sum()),
                    "weeks_at_25%_or_better_%": round(100 * (r >= 25).mean(), 1),
                    "weeks_25%_primaries_only_no_recovery_%": round(100 * ((r >= 25) & (wk.recovery_steps_used == 0)).mean(), 1),
                    "week_return_deciles_%": [round(x, 2) for x in np.percentile(r, [0, 10, 25, 50, 75, 90, 100])]})
    out["by_symbol"] = {s: block(g) for s, g in tr.groupby("symbol")} if len(tr) else {}
    out["by_layer"] = {s: block(g) for s, g in tr.groupby("layer")} if len(tr) else {}
    return out


def gate(m: dict) -> dict:
    g = {"weeks_at_+25%>=30%": m.get("weeks_at_25%_or_better_%", 0) >= 30,"green_weeks>=85%": m.get("green_weeks_%", 0) >= 85, "profit_factor>=2.0": m.get("profit_factor", 0) >= 2.0,
         "max_drawdown<=12%": m["max_drawdown_%"] >= -12, "win_rate>=55%": m.get("win_rate_%", 0) >= 55,
         "trades_per_week_2-3": 2 <= m.get("avg_trades_per_week", 0) <= 3, "no_week_below_-8%": m.get("worst_week_%", -100) >= -8}
    g["PASS"] = all(g.values())
    return g


def main(argv):
    cfg = load_cfg()
    syms = list(cfg["symbols"])
    if "--symbols" in argv:
        syms = argv[argv.index("--symbols") + 1].split(",")
    bt = cfg["backtest"]
    data = {s: cached_m1(s, bt["start"], bt["end"]) for s in syms}
    data = {s: d for s, d in data.items() if len(d)}
    first = max(d.index[0] for d in data.values()) + pd.Timedelta(days=bt["warmup_days"])
    last = min(d.index[-1] for d in data.values())
    split = first + (last - first) * bt["split"]
    OUT.mkdir(exist_ok=True)
    report = {"symbols": list(data), "period": [str(first), str(last)], "split_at": str(split),
              "calendar": cfg["calendar"]["backtest_source"],
              "gold": "excluded: XAU is not part of the FX contract or gate (PAXG token != XAUUSD spot)"}
    for name, (a, b) in {"in_sample_70": (first, split), "out_of_sample_30": (split, last), "full": (first, last)}.items():
        eng = run(cfg, data, bt["capitals"][0], a, b)
        m = metrics(eng, bt["capitals"][0])
        report[name] = {"metrics": m, "gate": gate(m)}
        if name == "full":
            from .funnel import funnel
            fn = funnel(eng, cfg)
            fn.to_csv(OUT / "funnel.csv", index=False)
            report["funnel"] = fn.to_dict(orient="records")
            pd.DataFrame(eng.closed).to_csv(OUT / "trades.csv", index=False)
            pd.DataFrame(eng.weeks).to_csv(OUT / "weekly.csv", index=False)
            pd.DataFrame(eng.log).to_csv(OUT / "decisions.csv", index=False)
    # Variant: week-open recovery instead of nothing (the flat-Friday rule stays in both)
    vcfg = json.loads(json.dumps(cfg)); vcfg["recovery"]["week_open_recovery"] = True
    vm = metrics(run(vcfg, data, bt["capitals"][0], first, last), bt["capitals"][0])
    keys = ("worst_week_%", "max_drawdown_%", "median_week_%", "green_weeks_%", "avg_R", "total_return_%", "trades")
    report["variant_week_open_recovery"] = {"flat_friday_only": {k: report["full"]["metrics"].get(k) for k in keys},
                                            "with_week_open_recovery": {k: vm.get(k) for k in keys}}
    # Validation against the simulation, and the abort lines
    fm, v = report["full"]["metrics"], cfg["validation"]
    report["validation"] = {
        "losers_%": [fm.get("losers_%"), v["simulated"]["losers_%"]],
        "tp1_rate_%": [fm.get("tp1_rate_%"), v["simulated"]["tp1_rate_%"]],
        "tp2_rate_%": [fm.get("tp2_rate_%"), v["simulated"]["tp2_rate_%"]],
        "net_R_per_trade": [fm.get("avg_R"), v["simulated"]["net_R_per_trade"]],
        "green_weeks_%": [fm.get("green_weeks_%"), v["simulated"]["green_weeks_%"]],
        "edge_present (net R >= %.2f)" % v["edge_min_net_R"]: (fm.get("avg_R") or -9) >= v["edge_min_net_R"]}
    a = v["abort_if"]
    report["abort_lines"] = {
        f"net R per trade < {a['net_R_per_trade_below']}": (fm.get("avg_R") or -9) < a["net_R_per_trade_below"],
        f"green weeks < {a['green_weeks_below_%']}%": (fm.get("green_weeks_%") or 0) < a["green_weeks_below_%"],
        f"max drawdown worse than {a['max_drawdown_worse_than_%']}%": fm["max_drawdown_%"] < a["max_drawdown_worse_than_%"],
        f"TP1 rate < {a['tp1_rate_below_%']}%": (fm.get("tp1_rate_%") or 0) < a["tp1_rate_below_%"]}
    report["ABANDON"] = any(report["abort_lines"].values())
    inv = {}
    for cap in bt["capitals"]:
        m = metrics(run(cfg, data, cap, first, last), cap)
        inv[cap] = {k: m.get(k) for k in ("worst_week_%", "max_drawdown_%", "total_return_%", "trades", "win_rate_%",
                                          "green_weeks_%", "weeks_at_25%_or_better_%")}
    report["capital_invariance"] = inv
    report["gate_addition_no_week_below_-8%_at_all_capitals"] = all((v.get("worst_week_%") or -100) >= -8 for v in inv.values())
    ex, sz = cfg["exits"], cfg["sizing"]
    w_full = ex["tp1_close"] * ex["tp1_r"] + (1 - ex["tp1_close"]) * ex["tp2_r"]
    report["payoff_check"] = {"full_winner_R_runner_at_TP2": round(w_full, 2),
                              "three_full_winners_at_base_risk_%": round(100 * ((1 + sz["base_risk"] * w_full) ** 3 - 1), 2),
                              "meets_25%": (1 + sz["base_risk"] * w_full) ** 3 - 1 >= 0.25}
    report = json.loads(json.dumps(report, default=lambda o: o.item() if hasattr(o, "item") else str(o)))
    (OUT / "backtest.json").write_text(json.dumps(report, indent=1))
    (OUT / "SUMMARY.md").write_text(summary(report))
    print(summary(report))


def summary(r: dict) -> str:
    fm = r["full"]["metrics"]
    L = [f"**Goal check:** mean week {fm.get('mean_week_%')}%, median week {fm.get('median_week_%')}%, green weeks {fm.get('green_weeks_%')}% vs goal 25-30% every week, 100% green (gap {round(25 - (fm.get('mean_week_%') or 0), 1)} pts/week).", "",
         f"# FX gate report (un-tuned)", "", f"Period {r['period'][0]} → {r['period'][1]}, split {r['split_at']}.",
         f"Calendar: {r['calendar']}", f"Gold: {r['gold']}", ""]
    for name in ("full", "in_sample_70", "out_of_sample_30"):
        m, g = r[name]["metrics"], r[name]["gate"]
        L += [f"## {name}", "",
              f"- **Worst week: {m.get('worst_week_%')}%**  ·  **Max drawdown: {m['max_drawdown_%']}%**",
              f"- Weeks at +25% or better: {m.get('weeks_at_25%_or_better_%')}% (primaries only, no recovery: {m.get('weeks_25%_primaries_only_no_recovery_%')}%)",
              f"- Green weeks {m.get('green_weeks_%')}% · win rate {m.get('win_rate_%')}% · profit factor {m.get('profit_factor')} · avg R {m.get('avg_R')}",
              f"- Trades {m.get('trades')} · weeks traded {m.get('weeks_traded')} · trades/week {m.get('avg_trades_per_week')} · total return {m['total_return_%']}%",
              f"- Gate: " + ", ".join(f"{k} {'PASS' if v else 'FAIL'}" for k, v in g.items()), ""]
    L += ["## Capital invariance", "", "| Start | Worst week | Max DD | Return | Trades | Win rate | Green weeks | +25% weeks |", "|---|---|---|---|---|---|---|---|"]
    for cap, v in r["capital_invariance"].items():
        L.append(f"| ${cap} | {v['worst_week_%']}% | {v['max_drawdown_%']}% | {v['total_return_%']}% | {v['trades']} | {v['win_rate_%']}% | {v['green_weeks_%']}% | {v['weeks_at_25%_or_better_%']}% |")
    L += ["", "## Validation vs simulation (actual, simulated)", ""] + [f"- {k}: {v}" for k, v in r["validation"].items()]
    L += ["", f"## ABORT LINES — abandon if any is true: {'ABANDON' if r['ABANDON'] else 'none triggered'}", ""] + \
         [f"- {k}: {'TRIGGERED' if v else 'ok'}" for k, v in r["abort_lines"].items()]
    L += ["", "## Variant: week-open recovery vs flat Friday only", ""] + \
         [f"- {k}: {v}" for k, v in r["variant_week_open_recovery"].items()]
    L += ["", f"No week below -8% at every capital: {r['gate_addition_no_week_below_-8%_at_all_capitals']}",
          f"Payoff check: {r['payoff_check']}", "", "## Funnel (full period)", "",
          "| Pair | Detected (A/B) | ≥ floor | Armed | Filled | Aborted | Top discard reasons |", "|---|---|---|---|---|---|---|"]
    for f in r["funnel"]:
        top = ", ".join(f"{k} {v}" for k, v in list(f["discard_reasons"].items())[:4])
        L.append(f"| {f['pair']} | {f['setups_detected']} ({f['  layer_A']}/{f['  layer_B']}) | {f['passing_score_floor']} | {f['armed']} | {f['entries_filled']} | {f['aborted_before_fill']} | {top} |")
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    main(sys.argv[1:])
