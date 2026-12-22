"""Position sizing engine: risk % of equity -> lots, with rounding, band re-derivation,
cent-account detection and volatility adjustment. No capital assumptions."""
from __future__ import annotations

import math

from .structure import pip_size
from .instruments import contract_size


def is_cent(cfg: dict, account_currency: str | None = None) -> bool:
    cur = account_currency or cfg["account"]["currency"]
    return cfg["account"]["type"] == "cent" or cur in cfg["account"]["cent_currencies"]


def pip_value_per_lot(symbol: str, quote_to_account: float, cfg: dict, cent: bool = False) -> float:
    """Account-currency value of one pip for one lot. Cent accounts: a lot is contract/divisor
    units and money is counted in cents, so the divisor switches automatically."""
    sz = cfg["sizing"]
    units = contract_size(symbol, cfg) / (sz["cent_divisor"] if cent else 1)
    money_scale = 100.0 if cent else 1.0
    return units * pip_size(symbol) * quote_to_account * money_scale


def base_risk(equity: float, deposit: float, m15_atr_ratio: float, cfg: dict) -> float:
    sz = cfg["sizing"]
    r = sz["scaled_risk"] if equity > sz["scale_when_equity_x"] * deposit else sz["base_risk"]
    if math.isfinite(m15_atr_ratio) and m15_atr_ratio > sz["high_vol_threshold"]:
        r *= sz["high_vol_mult"]
    return r


def size(equity: float, risk_frac: float, stop_pips: float, pv_lot: float, cfg: dict, band_mult: float = 1.0):
    """Returns (lots, stop_pips_used, actual_risk_frac, note). lots == 0 means skip.
    band_mult scales the 0.5%-2.25% band for recovery entries (gap report, conflict 2)."""
    sz = cfg["sizing"]
    step, min_lot = sz["lot_step"], sz["min_lot"]
    lo, hi = sz["min_risk"] * band_mult, sz["max_risk"] * band_mult
    risk_amt = equity * risk_frac
    if stop_pips <= 0 or pv_lot <= 0 or risk_amt <= 0:
        return 0.0, stop_pips, 0.0, "invalid"
    lots = math.floor(risk_amt / (stop_pips * pv_lot) / step + 1e-9) * step
    lots = max(lots, min_lot)
    actual = lots * stop_pips * pv_lot / equity
    note = "ok"
    if actual < lo or actual > hi:
        # re-derive the stop distance so this lot risks the intended amount, then re-round
        stop_pips = risk_amt / (lots * pv_lot)
        lots = max(math.floor(risk_amt / (stop_pips * pv_lot) / step + 1e-9) * step, min_lot)
        actual = lots * stop_pips * pv_lot / equity
        note = "stop_rederived"
    return round(lots, 2), stop_pips, actual, note
