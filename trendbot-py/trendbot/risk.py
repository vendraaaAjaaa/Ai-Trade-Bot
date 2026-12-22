"""Risk limits that sit between the signal engine and the executor."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class GuardConfig:
    halve_at: float = 0.15      # drawdown from peak that halves the book
    resume_full_below: float = 0.10
    halt_at: float = 0.25       # drawdown from peak that flattens the book
    halt_days: int = 30
    enabled: bool = True


class DrawdownGuard:
    """State machine: 1.0 normal, 0.5 after a 15% drawdown, 0.0 after 25% for 30 days.
    After a halt the peak resets and the book restarts at half size."""

    def __init__(self, cfg: GuardConfig = GuardConfig(), equity: float = 1.0):
        self.cfg, self.peak, self.mult, self.halt_left = cfg, equity, 1.0, 0

    def update(self, equity: float) -> float:
        c = self.cfg
        if not c.enabled:
            return 1.0
        if self.halt_left > 0:
            self.halt_left -= 1
            if self.halt_left == 0:
                self.peak, self.mult = equity, 0.5
            else:
                self.mult = 0.0
            return self.mult
        self.peak = max(self.peak, equity)
        dd = 1.0 - equity / self.peak
        if dd >= c.halt_at:
            self.mult, self.halt_left = 0.0, c.halt_days
        elif dd >= c.halve_at:
            self.mult = 0.5
        elif dd < c.resume_full_below:
            self.mult = 1.0
        return self.mult

    def state(self) -> dict:
        return dict(peak=self.peak, mult=self.mult, halt_left=self.halt_left)

    @classmethod
    def from_state(cls, cfg: GuardConfig, s: dict) -> "DrawdownGuard":
        g = cls(cfg)
        g.peak, g.mult, g.halt_left = s["peak"], s["mult"], s["halt_left"]
        return g


def check_fresh(index: pd.DatetimeIndex, now: pd.Timestamp, max_age_days: float = 1.5) -> None:
    """Refuse to trade on stale data."""
    if len(index) == 0:
        raise ValueError("no data")
    age = (now - index[-1]).total_seconds() / 86400
    if age > max_age_days:
        raise ValueError(f"stale data: last bar {index[-1]} is {age:.1f} days old")


MAX_DAILY_MOVE = 0.8    # a bigger one-day move is treated as suspect (bad tick, or a real crash or squeeze)


def unusable_prices(close: pd.DataFrame) -> dict[str, str]:
    """Coins whose last price cannot be used at all."""
    last = close.iloc[-1]
    out = {}
    for c in close.columns:
        if pd.isna(last[c]):
            out[c] = "hilang"
        elif last[c] <= 0:
            out[c] = "nol atau negatif"
    return out


def big_moves(close: pd.DataFrame, max_daily_move: float = MAX_DAILY_MOVE) -> dict[str, float]:
    """Coins whose last one-day move is implausibly large."""
    last, prev = close.iloc[-1], close.iloc[-2]
    out = {}
    for c in close.columns:
        if pd.notna(last[c]) and pd.notna(prev[c]) and prev[c] > 0:
            move = float(last[c] / prev[c] - 1)
            if abs(move) > max_daily_move:
                out[c] = move
    return out


def clamp_overlay(multipliers: dict[str, float]) -> dict[str, float]:
    """The AI filter may only shrink a position: every multiplier is clamped into [0, 1]."""
    out = {}
    for k, v in multipliers.items():
        try:
            f = float(v)
        except (TypeError, ValueError):
            f = 0.0                      # unreadable answer means: do not add risk
        out[k] = 0.0 if np.isnan(f) else min(1.0, max(0.0, f))
    return out
