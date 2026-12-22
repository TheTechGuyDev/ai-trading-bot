# FX gate report (un-tuned)

Period 2023-12-04 00:00:00+00:00 → 2026-12-18 21:59:00+00:00, split 2026-01-19 15:23:17.999999992+00:00.
Calendar: SUBSTITUTE: high-impact USD releases detected from EURUSD price spikes at scheduled minutes (08:30 and 14:00 New York). Backtest only.
Gold: excluded: XAU is not part of the FX contract or gate (PAXG token != XAUUSD spot)

## full

- **Worst week: -10.63%**  ·  **Max drawdown: -46.89%**
- Weeks at +25% or better: 0.0% (primaries only, no recovery: 0.0%)
- Green weeks 35.0% · win rate 32.0% · profit factor 0.76 · avg R -0.11
- Trades 194 · weeks traded 103 · trades/week 1.88 · total return -43.71%
- Gate: weeks_at_+25%>=30% FAIL, green_weeks>=85% FAIL, profit_factor>=2.0 FAIL, max_drawdown<=12% FAIL, win_rate>=55% FAIL, trades_per_week_2-3 FAIL, no_week_below_-8% FAIL, PASS FAIL

## in_sample_70

- **Worst week: -10.63%**  ·  **Max drawdown: -42.2%**
- Weeks at +25% or better: 0.0% (primaries only, no recovery: 0.0%)
- Green weeks 35.9% · win rate 30.6% · profit factor 0.78 · avg R -0.09
- Trades 160 · weeks traded 78 · trades/week 2.06 · total return -34.29%
- Gate: weeks_at_+25%>=30% FAIL, green_weeks>=85% FAIL, profit_factor>=2.0 FAIL, max_drawdown<=12% FAIL, win_rate>=55% FAIL, trades_per_week_2-3 PASS, no_week_below_-8% FAIL, PASS FAIL

## out_of_sample_30

- **Worst week: -4.32%**  ·  **Max drawdown: -22.19%**
- Weeks at +25% or better: 0.0% (primaries only, no recovery: 0.0%)
- Green weeks 32.0% · win rate 36.4% · profit factor 0.68 · avg R -0.19
- Trades 33 · weeks traded 25 · trades/week 1.32 · total return -11.45%
- Gate: weeks_at_+25%>=30% FAIL, green_weeks>=85% FAIL, profit_factor>=2.0 FAIL, max_drawdown<=12% FAIL, win_rate>=55% FAIL, trades_per_week_2-3 FAIL, no_week_below_-8% PASS, PASS FAIL

## Capital invariance

| Start | Worst week | Max DD | Return | Trades | Win rate | Green weeks | +25% weeks |
|---|---|---|---|---|---|---|---|
| $500 | -10.63% | -46.89% | -43.71% | 194 | 32.0% | 35.0% | 0.0% |
| $2000 | -10.79% | -50.42% | -45.73% | 192 | 30.7% | 35.9% | 0.0% |
| $10000 | -11.0% | -51.08% | -46.37% | 192 | 30.7% | 35.0% | 0.0% |
| $100000 | -11.02% | -51.09% | -46.34% | 192 | 30.7% | 35.0% | 0.0% |

No week below -8% at every capital: False
Payoff check: {'full_winner_R_runner_at_TP2': 5.15, 'three_full_winners_at_base_risk_%': 29.55, 'meets_25%': True}

## Funnel (full period)

| Pair | Detected (A/B) | ≥ floor | Armed | Filled | Aborted | Top discard reasons |
|---|---|---|---|---|---|---|
| AUDUSD | 393 (256/137) | 109 | 43 | 40 | 3 | score_below_floor 170, outside_window 133, h1_opposed_no_ob 114, no_slot 88 |
| EURGBP | 117 (117/0) | 20 | 1 | 1 | 0 | score_below_floor 49, h1_opposed_no_ob 48, outside_window 43, no_slot 38 |
| EURUSD | 524 (410/114) | 152 | 47 | 39 | 8 | score_below_floor 201, h1_opposed_no_ob 171, outside_window 170, no_slot 140 |
| GBPJPY | 859 (859/0) | 123 | 13 | 10 | 3 | h1_opposed_no_ob 425, score_below_floor 311, no_slot 239, planned_winner_below_min_r 237 |
| GBPUSD | 705 (561/144) | 203 | 60 | 56 | 4 | h1_opposed_no_ob 257, score_below_floor 245, outside_window 212, no_slot 206 |
| USDCAD | 521 (443/78) | 150 | 30 | 22 | 8 | score_below_floor 189, outside_window 186, no_slot 185, h1_opposed_no_ob 182 |
| USDJPY | 727 (649/78) | 201 | 32 | 26 | 6 | h1_opposed_no_ob 278, score_below_floor 248, outside_window 220, no_slot 204 |
