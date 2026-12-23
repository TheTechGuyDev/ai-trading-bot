"""Telegram alerts: a message whenever a paper account opens or closes a trade,
or its kill switch triggers.

Needs two GitHub Actions secrets: TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.
Without them, alerts are skipped and trading carries on. A failed alert never
stops the bot.

  python -m bot.notify test     # send a test message
"""
from __future__ import annotations

import html
import os
import sys

import requests

ACCOUNT_LABEL = {"ai": "Crypto · AI filter on", "base": "Crypto · no AI filter", "gold_ai": "Gold · trend engine"}
REASONS = {"stop": "Stop-loss", "take_profit": "Take-profit", "signal": "Exit signal", "time": "Time limit"}


def enabled() -> bool:
    return bool(os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"))


def send(text: str) -> bool:
    """Send one message. Returns True if Telegram accepted it."""
    if not enabled():
        return False
    token, chat = os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"]
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": text, "parse_mode": "HTML",
                                "disable_web_page_preview": True}, timeout=15)
        if not r.ok:
            # never print the URL: it contains the token
            print(f"telegram: send failed ({r.status_code}): {r.text[:200]}")
        return r.ok
    except requests.RequestException as e:
        print(f"telegram: send failed ({type(e).__name__})")
        return False


def _money(x: float) -> str:
    return f"${x:,.2f}" if x >= 1 else f"${x:,.4f}"


def _price(x: float) -> str:
    return f"${x:,.2f}" if x >= 100 else f"${x:,.4f}"


def open_msg(account: str, sym: str, p: dict, equity: float) -> str:
    stop_pct = 100 * (p["stop"] / p["entry_price"] - 1)
    head = "🔻 <b>SELL (short) " if p.get("side") == "short" else "🟢 <b>BUY "
    return (f"{head}{html.escape(sym)}</b>  ·  paper, {ACCOUNT_LABEL.get(account, account)}\n"
            f"Strategy: {html.escape(p['strategy'])}\n"
            f"Entry: {_price(p['entry_price'])}  ·  size {_money(p['qty'] * p['entry_price'])}\n"
            f"Stop-loss: {_price(p['stop'])} ({stop_pct:+.1f}%)\n"
            f"Balance: {_money(equity)}")


def close_msg(account: str, t: dict, equity: float) -> str:
    win = t["pnl"] > 0
    reason = "Trailing stop (profit locked)" if t["exit_reason"] == "stop" and win else REASONS.get(t["exit_reason"], t["exit_reason"])
    icon = "✅" if win else "🔴"
    action = "BUY BACK (close short)" if t.get("side") == "short" else "SELL"
    return (f"{icon} <b>{action} {html.escape(t['symbol'])}</b>  ·  paper, {ACCOUNT_LABEL.get(account, account)}\n"
            f"Result: <b>{100 * t['return']:+.2f}%</b> ({'+' if win else '-'}{_money(abs(t['pnl']))})\n"
            f"Entry {_price(t['entry_price'])} → exit {_price(t['exit_price'])}\n"
            f"Why: {reason}  ·  held {t['bars'] * 4}h\n"
            f"Balance: {_money(equity)}")


def halt_msg(account: str, reason: str) -> str:
    return (f"⛔ <b>Kill switch triggered</b>  ·  paper, {ACCOUNT_LABEL.get(account, account)}\n"
            f"{html.escape(reason or '')}\nNo new trades until it is reset.")


def trade_events(account: str, before: dict, after: dict, equity: float) -> list[str]:
    """Messages for everything that happened between two saved states, oldest first."""
    events = []  # (time, message)
    prev_last = before.get("last_processed") or ""
    new_trades = after["trades"][len(before["trades"]):]
    for t in new_trades:
        # a trade opened and closed inside this run also gets its BUY message
        if t["symbol"] not in before["positions"] and t["entry_time"] > prev_last:
            p = {"strategy": t["strategy"], "side": t.get("side", "long"), "entry_price": t["entry_price"], "qty": t["qty"],
                 "stop": t["entry_price"]}  # original stop unknown once closed
            msg = open_msg(account, t["symbol"], p, equity).replace(
                f"Stop-loss: {_price(t['entry_price'])} (+0.0%)\n", "")
            events.append((t["entry_time"], msg))
        events.append((t["exit_time"], close_msg(account, t, equity)))
    for sym, p in after["positions"].items():
        if sym not in before["positions"] or before["positions"][sym]["entry_time"] != p["entry_time"]:
            events.append((p["entry_time"], open_msg(account, sym, p, equity)))
    if after.get("halted") and not before.get("halted"):
        events.append(("~", halt_msg(account, after.get("halt_reason"))))
    return [m for _, m in sorted(events, key=lambda e: e[0])]


if __name__ == "__main__":
    if sys.argv[1:2] == ["test"]:
        if not enabled():
            sys.exit("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are not set")
        ok = send("✅ <b>Trading bot connected</b>\nYou'll get a message here whenever a paper account opens or closes a trade.")
        sys.exit(0 if ok else 1)
