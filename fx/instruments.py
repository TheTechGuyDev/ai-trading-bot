"""Per-instrument specs (pip, price scale, contract size, spread limits) from fx/config.json."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def _syms() -> dict:
    return json.loads((Path(__file__).parent / "config.json").read_text())["symbols"]


def spec(symbol: str) -> dict:
    return _syms().get(symbol, {})


def pip_size(symbol: str) -> float:
    s = spec(symbol)
    if "pip" in s:
        return s["pip"]
    return 0.01 if symbol.endswith("JPY") else 0.0001


def point_scale(symbol: str) -> int:
    s = spec(symbol)
    if "point_scale" in s:
        return s["point_scale"]
    return 1000 if symbol.endswith("JPY") else 100000


def contract_size(symbol: str, cfg: dict) -> float:
    return spec(symbol).get("contract_size", cfg["sizing"]["contract_size"])


def max_spread(symbol: str, cls: str, cfg: dict) -> float:
    s = spec(symbol)
    if "max_spread_pips" in s:
        return s["max_spread_pips"]
    return cfg["invalidation"]["max_spread_major" if cls == "major" else "max_spread_cross"]


def raw_max_spread(symbol: str, cls: str, cfg: dict) -> float:
    s = spec(symbol)
    return s.get("raw_max_spread_pips", cfg["account"]["raw_max_spread"].get(cls, 1.5))
