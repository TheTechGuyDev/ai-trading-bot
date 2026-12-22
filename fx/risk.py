"""Recovery state machine, weekly target lock and circuit breakers (pure state, no I/O)."""
from __future__ import annotations


class Recovery:
    """Per (symbol, side): after a losing close, the next fresh trigger in that symbol and
    direction is a recovery entry at steps[k] x base risk. Max steps per week; weekly loss
    floor and de-risking switch it off."""

    def __init__(self, cfg: dict):
        r = cfg["recovery"]
        self.mode, self.steps, self.max_week = r["mode"], r["steps"], r["max_steps_week"]
        self.floor = r["weekly_loss_floor"]
        self.pending: dict[tuple, int] = {}   # (symbol, side) -> next step index (0-based)
        self.used_week = 0

    def new_week(self):
        self.pending.clear()
        self.used_week = 0

    def multiplier(self, key, enabled: bool) -> tuple[float, int | None]:
        if self.mode != "reentry" or not enabled or key not in self.pending or self.used_week >= self.max_week:
            return 1.0, None
        k = self.pending[key]
        return self.steps[k], k

    def on_entry(self, step: int | None):
        if step is not None:
            self.used_week += 1

    def on_close(self, key, pnl: float, step: int | None):
        if pnl >= 0:
            self.pending.pop(key, None)
            return
        nxt = 0 if step is None else step + 1
        if nxt < len(self.steps):
            self.pending[key] = nxt
        else:
            self.pending.pop(key, None)   # after the last step the loss is accepted


class Week:
    def __init__(self, key: str, start_equity: float):
        self.key, self.start = key, start_equity
        self.primaries = self.reserve = self.executions = 0
        self.locked = self.flattened = self.closed_red = False
        self.derisk = False
        self.red_days = 0
        self.r_sum = 0.0
        self.trades = 0
        self.fail_reasons: list[str] = []


class Day:
    def __init__(self, key: str, start_equity: float):
        self.key, self.start = key, start_equity
        self.realized = 0.0
        self.loss_hit = False
        self.traded = False
        self.a_winner_closes: list = []
