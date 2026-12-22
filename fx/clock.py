"""Session clock: broker server time, trading windows, affinity, week/day keys."""
from __future__ import annotations

import pandas as pd


def _hm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


class SessionClock:
    def __init__(self, cfg: dict):
        st, se = cfg["server_time"], cfg["sessions"]
        self.tz, self.offset = st["anchor_tz"], pd.Timedelta(hours=st["offset_hours"])
        close_gap = se["no_entry_before_close_min"]
        self.windows = {name: (_hm(a), _hm(b)) for name, (a, b) in ((k, se[k]) for k in ("london", "ny"))}
        # entries allowed from window open until (window close - no_entry_before_close_min)
        self.entry = {k: (a, b - close_gap) for k, (a, b) in self.windows.items()}
        self.friday_cutoff = _hm(se["friday_cutoff"])
        self.arm = (_hm(se["arm_window"][0]), _hm(se["arm_window"][1]))
        self.symbols = cfg["symbols"]
        rr = cfg["scoring"]["reserve_release"]
        self.reserve_weekday, self.reserve_min = rr["weekday"], _hm(rr["time"])

    def server(self, ts_utc) -> pd.Timestamp | pd.DatetimeIndex:
        """UTC timestamp(s) -> naive server time."""
        return ts_utc.tz_convert(self.tz).tz_localize(None) + self.offset

    @staticmethod
    def minute_of_day(t: pd.Timestamp) -> int:
        return t.hour * 60 + t.minute

    def window_of(self, t: pd.Timestamp, for_entry: bool = True) -> str | None:
        m = self.minute_of_day(t)
        for name, (a, b) in (self.entry if for_entry else self.windows).items():
            if a <= m < b:
                return name
        return None

    def entry_allowed(self, t: pd.Timestamp) -> str | None:
        """Window name if a new entry may be placed/filled at server time t, else None."""
        if t.weekday() >= 5:
            return None
        if t.weekday() == 4 and self.minute_of_day(t) >= self.friday_cutoff:
            return None
        return self.window_of(t, True)

    def in_arm_window(self, t: pd.Timestamp) -> bool:
        return self.arm[0] <= self.minute_of_day(t) < self.arm[1]

    def reserve_released(self, t: pd.Timestamp) -> bool:
        wd = t.weekday()
        return wd > self.reserve_weekday or (wd == self.reserve_weekday and self.minute_of_day(t) >= self.reserve_min)

    def affinity(self, symbol: str, window: str | None) -> bool:
        return window is not None and window in self.symbols[symbol]["affinity"]

    def next_window_close(self, t: pd.Timestamp) -> pd.Timestamp:
        """Server time of the end of the window containing t, or of the next window."""
        m = self.minute_of_day(t)
        day = t.normalize()
        for d in range(0, 8):
            for a, b in sorted(self.windows.values()):
                if d > 0 or m < b:
                    cand = day + pd.Timedelta(days=d) + pd.Timedelta(minutes=b)
                    if cand.weekday() < 5:
                        return cand
        return t

    @staticmethod
    def week_key(t: pd.Timestamp) -> str:
        iso = t.isocalendar()
        return f"{iso[0]}-W{iso[1]:02d}"

    @staticmethod
    def day_key(t: pd.Timestamp) -> str:
        return f"{t:%Y-%m-%d}"
