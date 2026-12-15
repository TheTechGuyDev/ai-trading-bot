import json
from pathlib import Path

import pytest

from bot.engine import Engine

CFG = json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text())


def bar(o, h, l, c, atr=1.0, **sig):
    row = {"open": o, "high": h, "low": l, "close": c, "atr": atr}
    for n in ("trend", "breakout", "meanrev"):
        row[f"{n}_entry"] = sig.get(f"{n}_entry", False)
        row[f"{n}_exit"] = sig.get(f"{n}_exit", False)
    return row


def test_entry_fills_next_open_with_fees_and_slippage():
    e = Engine(CFG)
    e.step("2025-01-01T00:00:00Z", {"X": bar(100, 101, 99, 100, trend_entry=True)})
    assert "X" not in e.s["positions"] and e.s["pending"]["X"]["side"] == "buy"
    e.step("2025-01-01T01:00:00Z", {"X": bar(102, 103, 101, 102)})
    p = e.s["positions"]["X"]
    assert p["entry_price"] == pytest.approx(102 * (1 + CFG["slippage"]))
    notional = p["qty"] * p["entry_price"]
    assert notional <= 20 * CFG["risk"]["max_position_fraction"] + 1e-9
    assert e.s["cash"] == pytest.approx(20 - notional * (1 + CFG["fee_rate"]))


def test_stop_gap_fills_at_open_not_stop():
    e = Engine(CFG)
    e.step("t0", {"X": bar(100, 101, 99, 100, trend_entry=True)})
    e.step("t1", {"X": bar(100, 100, 100, 100)})
    stop = e.s["positions"]["X"]["stop"]
    e.step("t2", {"X": bar(stop - 5, stop - 4, stop - 6, stop - 5)})
    assert not e.s["positions"]
    tr = e.s["trades"][-1]
    assert tr["exit_reason"] == "stop"
    assert tr["exit_price"] == pytest.approx((stop - 5) * (1 - CFG["slippage"]))
    assert tr["pnl"] < 0


def test_trailing_stop_only_moves_up():
    e = Engine(CFG)
    e.step("t0", {"X": bar(100, 101, 99, 100, trend_entry=True)})
    e.step("t1", {"X": bar(100, 110, 100, 109)})
    s1 = e.s["positions"]["X"]["stop"]
    e.step("t2", {"X": bar(109, 109, 107, 108)})
    assert e.s["positions"]["X"]["stop"] == s1


def test_kill_switch_blocks_new_entries():
    e = Engine(CFG)
    e.s["peak_equity"] = 100.0  # equity 20 is far below peak
    e.step("t0", {"X": bar(100, 101, 99, 100, trend_entry=True)})
    assert e.s["halted"] and "X" not in e.s["pending"]


def test_state_roundtrip_matches_continuous_run():
    bars = [bar(100, 101, 99, 100, trend_entry=True), bar(100, 104, 100, 103), bar(103, 106, 102, 105),
            bar(105, 105, 101, 102, trend_exit=True), bar(102, 103, 101, 102)]
    a = Engine(CFG)
    for i, b in enumerate(bars):
        a.step(f"t{i}", {"X": b})
    b1 = Engine(CFG)
    for i, b in enumerate(bars[:2]):
        b1.step(f"t{i}", {"X": b})
    b2 = Engine(CFG, state=json.loads(json.dumps(b1.s)))
    for i, b in enumerate(bars[2:], start=2):
        b2.step(f"t{i}", {"X": b})
    assert a.s["cash"] == pytest.approx(b2.s["cash"])
    assert len(a.s["trades"]) == len(b2.s["trades"]) == 1
