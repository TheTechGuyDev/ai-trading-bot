"""Funnel report: where setups are culled, per pair (from a run's decision log)."""
from __future__ import annotations

from collections import Counter

import pandas as pd


def funnel(eng, cfg) -> pd.DataFrame:
    log = pd.DataFrame(eng.log)
    rows = []
    floor = cfg["scoring"]["arm_floor"]
    for sym in sorted(eng.mk):
        d = log[log.get("symbol") == sym] if len(log) else log
        cand = d[d.action.isin(["discard", "armed"])] if len(d) else d
        disc = d[d.action == "discard"] if len(d) else d
        reasons, aborts = Counter(), Counter()
        for r in disc.reason.dropna():
            for x in str(r).split(";"):
                reasons[x] += 1
        for r in d[d.action == "abort"].reason.dropna() if len(d) else []:
            for x in str(r).split(";"):
                aborts[x] += 1
        rows.append({"pair": sym,
                     "setups_detected": len(cand),
                     "  layer_A": int((cand.layer == "A").sum()) if len(cand) else 0,
                     "  layer_B": int((cand.layer == "B").sum()) if len(cand) else 0,
                     "passing_score_floor": int((cand.score >= floor).sum()) if len(cand) and "score" in cand else 0,
                     "armed": int((d.action == "armed").sum()) if len(d) else 0,
                     "entries_filled": int((d.action == "fill").sum()) if len(d) else 0,
                     "aborted_before_fill": int((d.action == "abort").sum()) if len(d) else 0,
                     "abort_reasons": dict(aborts.most_common()),
                     "discard_reasons": dict(reasons.most_common())})
    return pd.DataFrame(rows)
