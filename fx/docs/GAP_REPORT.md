# Phase 0 — Gap report: existing build vs. performance contract

Date: 2026-12-22. Existing build = crypto (BTC/ETH/SOL) + gold (PAXG) trend/breakout engine
(`bot/engine.py`), basket engine (`bot/grid.py`), LightGBM filter, GitHub Actions paper runner.

| # | Section | Status | Where the existing build breaks the contract |
|---|---|---|---|
| 1 | Instrument & session matrix | **Violates** | Trades BTC/ETH/SOL/PAXG, 24/7, no session clock, no affinity weights. |
| 2 | Layer A: liquidity sweep | **Violates** | Not present. Entries are EMA-cross / Donchian breakout. |
| 3 | Layer B: post-news reversion | **Violates** | No calendar feed, no M1 logic. |
| 4 | Confluence score & 2–3 gate | **Violates** | No weekly counter; ML probability filter is not a 0–10 score; uses EMA/RSI/ADX/Bollinger, which the constraint bans. |
| 5 | Invalidation & abort | **Partial** | Stop is already the only exit authority and is never widened (compliant). No spread / ATR-regime / news abort. |
| 6 | Sizing engine | **Partial** | Risk-%-of-equity, no capital assumptions (compliant). Risk is 1% not 1.75%; no pip value, lot rounding, cent detection or 0.5–2.25% re-derivation. |
| 7 | Recovery layer | **Violates** | None. |
| 8 | Weekly target lock | **Violates** | None. |
| 9 | Circuit breakers | **Partial** | Daily cap 3% (contract 4.5%); max 3 positions total (compliant) but no per-symbol 2-cap; 20% drawdown kill (contract: 10% weekly equity guard); no red-day or feed-anomaly rules. |
| 10 | Execution (MT5) | **Violates** | No broker bridge. GitHub runners are Linux; MT5's Python API is Windows-only. |
| 11 | Validation | **Partial** | Walk-forward exists. No FX M5 data, no weekly gate metrics, no multi-capital check. |
| 12 | Deliverables | **Partial** | `config.json` exists but most parameters are hard-coded; no decision log, runbook or weekly/daily templates. |

Decision: the FX system is built as a **new package `fx/`**. The crypto/gold paper accounts keep
running untouched so the month-1 test is not disrupted. Nothing from `bot/` is reused for FX
signals (banned indicators); only the data-download helpers' patterns are reused.

## Conflicts inside the contract (flagged, with the resolution used)

1. **S2 target vs. S8 weekly target vs. S6 risk cap.** At 1.75% risk, +25% in a week needs
   ≈ 14.3 R from at most 3 primary trades (≈ 4.8 R each, no losers). TP2 is 4.5 R on only 40%
   of the position (60% closes at TP1), so a full winner is < 4.5 R. The S8 band is therefore
   only reachable with recovery steps (S7). Kept as specified; the backtest reports how often
   it is reached.
2. **S6 2.25% ceiling vs. S7 recovery 2.0x/3.5x/5.0x.** Resolution: the 0.5–2.25% band applies
   to base risk; recovery multiplies the base afterwards (otherwise S7 could never run).
3. **S7 step 3 (5.0x × 1.75% = 8.75%) vs. S9 daily cap 4.5% and S7 weekly floor 8%.**
   Resolution ("fewer trades" rule): a recovery entry's risk is clipped to the remaining daily
   budget and to the remaining 8% weekly budget; if the clipped risk is < 0.5%, the entry is skipped.
4. **S4 "arm between 07:00 and 11:00" vs. S1 New York window 12:30–15:30.** Resolution:
   candidates found in the NY window can only use the reserve slot (released Thursday 15:00
   if under target) or a recovery slot.
5. **S1 "no entries within 60 min of a session close"** removes 09:00–10:00 and 14:30–15:30
   from both windows. Applied literally: effective windows 07:00–09:00 and 12:30–14:30.
6. **"Server time".** Brokers differ. Default config: server = UTC+2 (UTC+3 during US DST),
   the common MT5 convention; one config value changes it.
7. **Volume.** Spot FX has no central volume; tick volume from the data feed is used.
