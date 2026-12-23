# Strategy research (net of costs)

Tested 468 strategy/timeframe/instrument combinations. Chosen on the first 2 years, judged on the last 12 months from 2025-12-19.

- Selected on training (Sharpe ≥ 0.8): 14; of those positive in the unseen year: 9
- All combinations positive in the unseen year: 129 of 468
- Does training rank predict the unseen year? rank correlation 0.603

- Combined portfolio Sharpe: training 2.16, unseen 0.55

| Sized so training worst month = | Unseen median month | p10 | p90 | Worst month | Losing months | +60% months | 12 months | Max DD | $100 → |
|---|---|---|---|---|---|---|---|---|---|
| 10% | 0.8% | -9.4% | 9.8% | -10.1% | 46.2% | 0 | 15.1% | -21.4% | $115.09 |
| 20% | 0.7% | -18.4% | 19.4% | -20.7% | 46.2% | 0 | 14.5% | -39.3% | $114.49 |
| 30% | -0.3% | -27.0% | 28.6% | -31.2% | 53.8% | 1 | -1.4% | -58.5% | $98.63 |

## Top 25 by training Sharpe

| Combination | Train Sharpe | Unseen Sharpe | Trades/week |
|---|---|---|---|
| USDJPY|1h|macd_signal | 1.61 | 0.02 | 8.8 |
| XAUUSD|4h|macd_zero | 1.35 | 0.44 | 0.9 |
| XAUUSD|4h|ema_cross_10_30 | 1.31 | 0.35 | 0.9 |
| USDJPY|1h|boll_break_20_2.5 | 1.26 | 0.34 | 2.4 |
| USDJPY|1h|boll_break_20_2.0 | 1.2 | 0.58 | 4.1 |
| XAUUSD|4h|ema_cross_50_200 | 0.96 | 1.23 | 0.2 |
| XAGUSD|4h|ema_cross_10_30 | 0.96 | 0.53 | 1.0 |
| XAUUSD|4h|boll_break_20_2.0 | 0.9 | -0.06 | 1.1 |
| XAGUSD|1h|ema_cross_20_50 | 0.88 | -0.4 | 2.1 |
| AUDUSD|4h|rsi_revert_14_30 | 0.87 | -1.48 | 0.5 |
| AUDUSD|1h|rsi_revert_14_30 | 0.83 | -0.54 | 1.8 |
| XAUUSD|1h|ema_cross_20_50 | 0.82 | -0.1 | 2.2 |
| XAUUSD|1h|macd_zero | 0.82 | 0.72 | 3.7 |
| XAUUSD|1h|donchian_55_20 | 0.8 | 0.78 | 1.4 |
| XAUUSD|4h|momentum_24 | 0.76 | 0.87 | 2.5 |
| XAGUSD|15min|ema_cross_50_200 | 0.73 | -0.37 | 2.8 |
| GBPUSD|4h|boll_revert_20_2.5 | 0.68 | 0.47 | 0.6 |
| XAUUSD|15min|ema_cross_20_50 | 0.65 | 0.69 | 8.6 |
| XAGUSD|4h|macd_zero | 0.65 | 0.1 | 1.0 |
| AUDUSD|4h|boll_revert_20_2.0 | 0.63 | 0.76 | 1.1 |
| USDJPY|15min|ema_cross_20_50 | 0.63 | -0.51 | 9.1 |
| EURUSD|4h|ema_cross_50_200 | 0.63 | 0.9 | 0.1 |
| USDJPY|15min|donchian_55_20 | 0.61 | -0.11 | 6.5 |
| XAUUSD|1h|ema_cross_10_30 | 0.6 | 0.97 | 3.7 |
| EURGBP|4h|boll_break_20_2.5 | 0.59 | -1.94 | 0.6 |
