"""Confluence scoring (0-10) for a candidate at its arming time."""
from __future__ import annotations

import math


def round_number_near(price: float, pip: float, step_pips: float, within_pips: float) -> bool:
    step = step_pips * pip
    nearest = round(price / step) * step
    return abs(price - nearest) <= within_pips * pip + 1e-12


def score(c: dict, ctx: dict, cfg: dict) -> tuple[float, dict]:
    """ctx: affinity (bool), h1_bias (int), fresh (bool), entry (float), pip, atr_ratio, spread_ok (bool)."""
    s = cfg["scoring"]
    lo, hi = s["atr_band"]
    comp = {
        "affinity": s["w_affinity"] if ctx["affinity"] else 0,
        "h1_alignment": s["w_h1_alignment"] if ctx["h1_bias"] == c["side"] else 0,
        "fresh": s["w_fresh"] if ctx["fresh"] else 0,
        "round_number": s["w_round_number"] if round_number_near(ctx["entry"], ctx["pip"], s["round_number_step_pips"],
                                                                 s["round_number_within_pips"]) else 0,
        "atr_band": s["w_atr_band"] if (math.isfinite(ctx["atr_ratio"]) and lo <= ctx["atr_ratio"] <= hi) else 0,
        "spread": s["w_spread"] if ctx["spread_ok"] else 0,
    }
    return float(sum(comp.values())), comp
