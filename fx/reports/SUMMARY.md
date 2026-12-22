**Goal check:** mean week 0.5%, median week -1.71%, green weeks 36.2% vs goal 25-30% every week, 100% green (gap 24.5 pts/week).

# FX gate report (un-tuned)

Period 2023-12-04 00:00:00+00:00 → 2026-12-18 21:59:00+00:00, split 2026-01-19 15:23:17.999999992+00:00.
Calendar: SUBSTITUTE: high-impact USD releases detected from EURUSD price spikes at scheduled minutes (08:30 and 14:00 New York). Backtest only.
Gold: excluded: XAU is not part of the FX contract or gate (PAXG token != XAUUSD spot)

## full

- **Worst week: -6.29%**  ·  **Max drawdown: -18.33%**
- Weeks at +25% or better: 0.0% (primaries only, no recovery: 0.0%)
- Green weeks 36.2% · win rate 38.2% · profit factor 1.23 · avg R 0.17
- Trades 89 · weeks traded 58 · trades/week 1.53 · total return 25.67%
- Gate: weeks_at_+25%>=30% FAIL, green_weeks>=85% FAIL, profit_factor>=2.0 FAIL, max_drawdown<=12% FAIL, win_rate>=55% FAIL, trades_per_week_2-3 FAIL, no_week_below_-8% PASS, PASS FAIL

## in_sample_70

- **Worst week: -6.29%**  ·  **Max drawdown: -18.33%**
- Weeks at +25% or better: 0.0% (primaries only, no recovery: 0.0%)
- Green weeks 37.2% · win rate 37.3% · profit factor 1.45 · avg R 0.28
- Trades 67 · weeks traded 43 · trades/week 1.56 · total return 35.97%
- Gate: weeks_at_+25%>=30% FAIL, green_weeks>=85% FAIL, profit_factor>=2.0 FAIL, max_drawdown<=12% FAIL, win_rate>=55% FAIL, trades_per_week_2-3 FAIL, no_week_below_-8% PASS, PASS FAIL

## out_of_sample_30

- **Worst week: -3.62%**  ·  **Max drawdown: -13.31%**
- Weeks at +25% or better: 0.0% (primaries only, no recovery: 0.0%)
- Green weeks 33.3% · win rate 40.9% · profit factor 0.72 · avg R -0.18
- Trades 22 · weeks traded 15 · trades/week 1.47 · total return -6.77%
- Gate: weeks_at_+25%>=30% FAIL, green_weeks>=85% FAIL, profit_factor>=2.0 FAIL, max_drawdown<=12% FAIL, win_rate>=55% FAIL, trades_per_week_2-3 FAIL, no_week_below_-8% PASS, PASS FAIL

## Capital invariance

| Start | Worst week | Max DD | Return | Trades | Win rate | Green weeks | +25% weeks |
|---|---|---|---|---|---|---|---|
| $500 | -6.29% | -18.33% | 25.67% | 89 | 38.2% | 36.2% | 0.0% |
| $2000 | -6.55% | -19.99% | 30.38% | 89 | 38.2% | 36.2% | 0.0% |
| $10000 | -6.6% | -20.57% | 28.72% | 89 | 38.2% | 36.2% | 0.0% |
| $100000 | -6.59% | -20.7% | 28.38% | 89 | 38.2% | 36.2% | 0.0% |

## Validation vs simulation (actual, simulated)

- losers_%: [61.8, 58]
- tp1_rate_%: [38.2, 42]
- tp2_rate_%: [9.0, 12]
- net_R_per_trade: [0.17, 0.148]
- green_weeks_%: [36.2, 50]
- edge_present (net R >= 0.20): False

## ABORT LINES — abandon if any is true: ABANDON

- net R per trade < 0.0: ok
- green weeks < 40%: TRIGGERED
- max drawdown worse than -20%: ok
- TP1 rate < 25%: ok

## Variant: week-open recovery vs flat Friday only

- flat_friday_only: {'worst_week_%': -6.29, 'max_drawdown_%': -18.33, 'median_week_%': -1.71, 'green_weeks_%': 36.2, 'avg_R': 0.17, 'total_return_%': 25.67, 'trades': 89}
- with_week_open_recovery: {'worst_week_%': -10.12, 'max_drawdown_%': -28.24, 'median_week_%': -1.79, 'green_weeks_%': 35.5, 'avg_R': 0.11, 'total_return_%': 12.11, 'trades': 98}

No week below -8% at every capital: True
Payoff check: {'full_winner_R_runner_at_TP2': 5.15, 'three_full_winners_at_base_risk_%': 29.55, 'meets_25%': True}

## Funnel (full period)

| Pair | Detected (A/B) | ≥ floor | Armed | Filled | Aborted | Top discard reasons |
|---|---|---|---|---|---|---|
| AUDUSD | 393 (256/137) | 109 | 0 | 0 | 0 | standard_account_spread 279, score_below_floor 170, outside_window 133, h1_opposed_no_ob 114 |
| EURGBP | 117 (117/0) | 20 | 1 | 1 | 0 | score_below_floor 49, h1_opposed_no_ob 48, outside_window 43, no_slot 33 |
| EURUSD | 524 (410/114) | 152 | 48 | 40 | 8 | score_below_floor 201, h1_opposed_no_ob 171, outside_window 170, no_slot 111 |
| GBPJPY | 859 (859/0) | 123 | 4 | 3 | 1 | h1_opposed_no_ob 425, standard_account_spread 354, score_below_floor 311, planned_winner_below_min_r 237 |
| GBPUSD | 705 (561/144) | 203 | 9 | 7 | 2 | standard_account_spread 352, h1_opposed_no_ob 257, score_below_floor 245, outside_window 212 |
| USDCAD | 521 (443/78) | 150 | 0 | 0 | 0 | standard_account_spread 339, score_below_floor 189, outside_window 186, h1_opposed_no_ob 182 |
| USDJPY | 727 (649/78) | 201 | 26 | 22 | 4 | h1_opposed_no_ob 278, score_below_floor 248, outside_window 220, standard_account_spread 219 |
| XAGUSD | 747 (660/87) | 196 | 1 | 1 | 0 | standard_account_spread 452, h1_opposed_no_ob 289, score_below_floor 262, outside_window 225 |
| XAUUSD | 734 (664/70) | 185 | 15 | 15 | 0 | standard_account_spread 320, h1_opposed_no_ob 293, score_below_floor 256, outside_window 222 |
