# AI Crypto Trading Bot

A crypto spot trading bot that buys only, never shorts. It uses two active strategies (trend and breakout) on 4-hour candles, a market-regime filter, a machine-learning trade filter, and strict risk limits. It runs on GitHub Actions for free.

**Current stage: paper trading (fake money).** Two accounts trade the same prices side by side:
- [`reports/ai/STATUS.md`](reports/ai/STATUS.md): AI filter **on**
- [`reports/base/STATUS.md`](reports/base/STATUS.md): AI filter off (baseline)

## Backtest results (4-hour candles, $20 start, fees and slippage included)

Settings were chosen using 2023–2024 only. 2025–2026 is the out-of-sample test.

| Year | Bot (no AI) | Bot + AI filter* | Buy & hold | Bot max drawdown (no AI / AI) |
|---|---|---|---|---|
| 2023 (from Mar) | +13.6% | n/a | +158% | -5.4% |
| 2024 | +2.0% | n/a | +83% | -8.5% |
| 2025 | +25.1% | +8.9% | -17% | -7.4% / -3.8% |
| 2026 | -6.3% | +3.5% | -52% | -14.7% / -7.3% |

\*Walk-forward: the AI was trained only on trades before each year it was tested on. Figures are from about 35 trades a year and will vary.

## How it works

| Part | File | What it does |
|---|---|---|
| Data | `bot/data.py` | Hourly candles for BTC, ETH and SOL from Coinbase's public API, combined into 4-hour candles. Bybit blocks US servers, and GitHub's are in the US. Prices differ by less than 0.1% between big exchanges. |
| Indicators | `bot/indicators.py` | EMA, ATR, RSI, ADX, Bollinger bands, Donchian channels, volume and volatility. Each value uses only past candles. |
| Strategies | `bot/strategies.py` | **Trend**: EMA crossover in a confirmed uptrend. **Breakout**: new 55-candle high on strong volume. No new buys while the 50-day trend is down. Mean reversion is built but switched off because it lost money in testing. |
| Engine | `bot/engine.py` | The backtester and the paper trader share this code. Orders fill at the next candle's open, with 0.1% fee and 0.05% slippage per side. Stops are checked inside each candle; if price gaps past a stop, the fill is the worse price. |
| Risk | `config.json` | 1% of the account at risk per trade, at most 33% of the account in one coin, at most 3 positions, no new trades after a 3% daily loss, and a permanent stop if the account falls 20% from its peak. |
| AI filter | `bot/ml.py` | LightGBM scores each signal's chance of winning and skips weak ones. It is tested walk-forward: trained only on data before the year it trades. |
| Backtest | `bot/backtest.py` | Replays history candle by candle and reports return, drawdown, Sharpe, win rate and profit factor against buy-and-hold. |
| Paper trading | `bot/paper.py` | Runs hourly on GitHub Actions (acts when a 4-hour candle closes), catches up on any missed candles, and saves its state to `state/` and its reports to `reports/`. |

## Telegram alerts

The bot sends a Telegram message whenever a paper account opens or closes a trade, if its kill switch triggers, or if a run fails. It needs two repository secrets (Settings → Secrets and variables → Actions): `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`. Without them, alerts are skipped and trading carries on. To test: Actions → Paper trade (every 15 min) → Run workflow → tick "Only send a Telegram test message".

## Commands

```bash
pip install -r requirements.txt
python -m bot.data                 # download/refresh history
python -m bot.backtest             # full backtest
python -m bot.backtest 2025-01-01  # backtest from a date
python -m bot.ml evaluate          # walk-forward test of the AI filter
python -m bot.ml train             # retrain the AI filter
python -m bot.paper                # one paper-trading step
python -m pytest -q tests
```

## Roadmap

1. Two weeks of paper trading. Review after week 1, retrain (automatic every Sunday), then review after week 2. Expect only a few trades in two weeks, so the first test is whether live behaviour matches the backtest.
2. If both weeks are positive and match the backtest: live trading with $20 on Bybit (trade-only API key, withdrawals disabled).
3. Add money only after live results hold up.

Trading carries risk. Past and paper results do not guarantee future results.
