# FX system runbook

All behaviour comes from `fx/config.json`. Every decision is a line in `fx/reports/decisions.csv`
(time, symbol, layer, side, score, components, action, reason).

## Run the backtest
- On GitHub (recommended, downloads prices directly): Actions → **FX backtest** → Run workflow.
  Optional argument: `--symbols EURUSD,GBPUSD`. Reports land in `fx/reports/`.
- Locally: `python -m fx.data EURUSD,GBPUSD 2025-10-01 2026-12-19` then `python -m fx.backtest`.

## Live controls (MT5 runner)

_The live runner (`fx/live.py`) is built in the MT5 demo step; these are the controls it will honour._
| Action | How |
|---|---|
| **Pause** (no new entries, positions keep their stops) | Create the file `fx/PAUSE`. Delete it to resume. |
| **Flatten** (cancel orders, close all positions) | Create `fx/FLATTEN`. The runner calls `MT5Executor.flatten("manual")`, then removes the file. |
| **Force a red-week close** | Create `fx/CLOSE_WEEK`. Flattens and marks the week `closed_red_by_guard` with reason `manual`. Trading resumes Monday 00:00 server time. |
| **Switch recovery mode** | Set `recovery.mode` to `"reentry"` (default) or `"hedge"` in `fx/config.json`. Takes effect on the next entry; open positions are not changed. |

The stop is the only exit authority once filled: no control widens a stop.

## Reports
- `fx/reports/weekly.csv`: Sunday snapshot per week: start/end equity, return, R multiple,
  green flag, trades, executions, recovery steps used, lock/flatten/guard flags, failed conditions.
- `fx/reports/trades.csv`: every closed trade with layer, slot, multiplier, score, R and exit reason.
- `fx/reports/decisions.csv`: one line per decision (armed / discard / abort / fill / exit / pause).
- `fx/reports/backtest.json`: metrics per symbol and aggregate, gate results, walk-forward split,
  capital-invariance table.

## Weekly report template
| Week | Start | End | Return | R | Green | Trades | Recovery steps | Locks / guard | Failed conditions |
|---|---|---|---|---|---|---|---|---|---|

## Daily report template
| Day | Start equity | Realized | Trades | Daily cap hit | Red-day streak | Aborts (by reason) |
|---|---|---|---|---|---|---|

## Module map
| Contract role | Module |
|---|---|
| Data feed | `fx/data.py` |
| Session clock | `fx/clock.py` |
| Sweep detector (Layer A) | `fx/sweep.py` (+ `fx/structure.py`: ATR, H1 structure, order blocks) |
| News handler (Layer B) | `fx/news.py` |
| Scoring engine | `fx/scoring.py` |
| Sizing engine | `fx/sizing.py` |
| Recovery state machine, target lock, circuit breakers | `fx/risk.py` (state) + `fx/engine.py` (enforcement) |
| Executor | `fx/executor_mt5.py` (live), simulated fills in `fx/engine.py` (backtest) |
| Reporter | `fx/backtest.py` (`metrics`, `gate`, CSV/JSON writers) |
