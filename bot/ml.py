"""AI trade filter: a LightGBM model that scores each entry signal (0-1 chance it wins).

Training data: every trade the strategies would have taken, run per symbol with
the portfolio limits switched off (so we learn from as many signals as possible).
Label: 1 if the trade made money after fees, else 0.

Honesty checks are built in: `evaluate` trains only on data BEFORE each test
year and then trades that year with the filter on (walk-forward), so the score
is never computed on data the model has seen.

  python -m bot.ml evaluate     # walk-forward test: does the filter help?
  python -m bot.ml train        # train on all data and save models/filter.txt
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from .backtest import FEATURES, load_cfg, load_frames, metrics, run
from .strategies import ALL

ROOT = Path(__file__).resolve().parent.parent
MODEL = ROOT / "models" / "filter.txt"
STRATS = [s.name for s in ALL]
PARAMS = dict(objective="binary", learning_rate=0.03, num_leaves=8, min_data_in_leaf=30,
              feature_fraction=0.8, bagging_fraction=0.8, bagging_freq=1, lambda_l2=5.0, verbose=-1, seed=7)
ROUNDS = 200


def _x(features: dict, strategy: str) -> list[float]:
    return [features[f] for f in FEATURES] + [1.0 if strategy == s else 0.0 for s in STRATS]


def training_trades(frames, cfg, start=None, end=None) -> pd.DataFrame:
    loose = copy.deepcopy(cfg)
    loose["risk"].update(daily_loss_limit=1.0, max_drawdown_kill=1.0, max_open_positions=1)
    loose["min_notional"] = 0.0
    rows = []
    for sym, df in frames.items():
        eng = run({sym: df}, loose, start, end)
        for t in eng.s["trades"]:
            rows.append({**t, "symbol": sym})
    return pd.DataFrame(rows)


def fit(trades: pd.DataFrame):
    import lightgbm as lgb
    X = np.array([_x(f, s) for f, s in zip(trades.features, trades.strategy)])
    y = (trades.pnl > 0).astype(int).to_numpy()
    return lgb.train(PARAMS, lgb.Dataset(X, y), num_boost_round=ROUNDS)


def as_filter(model):
    def score(sym: str, strategy: str, row: dict) -> float:
        return float(model.predict(np.array([_x(row["_features"], strategy)]))[0])
    return score


def load_filter():
    import lightgbm as lgb
    if not MODEL.exists():
        return None
    return as_filter(lgb.Booster(model_file=str(MODEL)))


def evaluate(cfg, frames, years=("2025", "2026")):
    all_trades = training_trades(frames, cfg)
    all_trades["entry_ts"] = pd.to_datetime(all_trades.entry_time)
    out = {}
    for y in years:
        cutoff = pd.Timestamp(f"{y}-01-01", tz="UTC")
        train = all_trades[all_trades.entry_ts < cutoff - pd.Timedelta(days=3)]  # gap: no overlap with test
        model = fit(train)
        start, end = f"{y}-01-01", f"{int(y) + 1}-01-01"
        base = metrics(run(frames, cfg, start, end), frames, start, end)
        res = {"train_trades": len(train), "no_filter": base}
        for th in (0.45, 0.5, 0.55):
            c = copy.deepcopy(cfg)
            c["ml_filter"]["threshold"] = th
            res[f"filter_{th}"] = metrics(run(frames, c, start, end, ml_filter=as_filter(model)), frames, start, end)
        out[y] = res
    return out


def train_and_save(cfg, frames):
    trades = training_trades(frames, cfg)
    model = fit(trades)
    MODEL.parent.mkdir(exist_ok=True)
    model.save_model(str(MODEL))
    meta = {"trained_on_trades": len(trades), "win_rate": float((trades.pnl > 0).mean()),
            "last_trade": str(trades.entry_time.max())}
    (MODEL.parent / "filter_meta.json").write_text(json.dumps(meta, indent=1))
    return meta


if __name__ == "__main__":
    cfg = load_cfg()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "evaluate"
    frames = load_frames(cfg, refresh=(cmd == "train"))
    if cmd == "train":
        print(json.dumps(train_and_save(cfg, frames), indent=1))
    else:
        keep = ["total_return_%", "max_drawdown_%", "sharpe", "trades", "win_rate_%", "profit_factor"]
        for y, res in evaluate(cfg, frames).items():
            print(f"== {y} (model trained on {res.pop('train_trades')} earlier trades)")
            for k, m in res.items():
                print(f"  {k:12s}", {kk: m.get(kk) for kk in keep})
