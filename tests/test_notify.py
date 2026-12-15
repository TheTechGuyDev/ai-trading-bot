import json
from pathlib import Path

from bot import notify
from bot.engine import Engine

CFG = json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text())


def bar(o, h, l, c, atr=1.0, **sig):
    row = {"open": o, "high": h, "low": l, "close": c, "atr": atr}
    for n in ("trend", "breakout", "meanrev"):
        row[f"{n}_entry"] = sig.get(f"{n}_entry", False)
        row[f"{n}_exit"] = sig.get(f"{n}_exit", False)
    return row


def run(eng, bars, start=0):
    for i, b in enumerate(bars, start):
        eng.step(f"2026-12-15T{i:02d}:00:00Z", {"BTC-USD": b})
        eng.s["last_processed"] = f"2026-12-15T{i:02d}:00:00Z"


def test_open_then_close_in_separate_runs():
    e = Engine(CFG); e.s["last_processed"] = None
    before = json.loads(json.dumps(e.s))
    run(e, [bar(100, 101, 99, 100, trend_entry=True), bar(100, 101, 99, 100)])
    msgs = notify.trade_events("ai", before, e.s, e.equity())
    assert len(msgs) == 1 and "BUY BTC-USD" in msgs[0] and "Stop-loss" in msgs[0]
    before = json.loads(json.dumps(e.s))
    run(e, [bar(100, 100, 90, 91)], start=2)
    msgs = notify.trade_events("ai", before, e.s, e.equity())
    assert len(msgs) == 1 and "SELL BTC-USD" in msgs[0] and "Stop-loss" in msgs[0]


def test_open_and_close_in_one_run_sends_both_in_order():
    e = Engine(CFG); e.s["last_processed"] = None
    before = json.loads(json.dumps(e.s))
    run(e, [bar(100, 101, 99, 100, trend_entry=True), bar(100, 101, 99, 100), bar(100, 100, 90, 91)])
    msgs = notify.trade_events("base", before, e.s, e.equity())
    assert [m.split("</b>")[0][-12:] for m in msgs] == ["BUY BTC-USD", "SELL BTC-USD"] or (
        "BUY" in msgs[0] and "SELL" in msgs[1])


def test_no_events_when_nothing_happens():
    e = Engine(CFG); e.s["last_processed"] = None
    before = json.loads(json.dumps(e.s))
    run(e, [bar(100, 101, 99, 100)])
    assert notify.trade_events("ai", before, e.s, e.equity()) == []


def test_send_is_skipped_without_secrets(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    assert notify.send("hi") is False
