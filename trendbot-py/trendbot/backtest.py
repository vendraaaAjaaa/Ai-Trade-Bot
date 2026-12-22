"""Daily panel backtest. Weights decided at the close of bar t are held during bar t+1
(a 24/7 market fills at about the previous close). Costs are charged per side on turnover."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .risk import MAX_DAILY_MOVE, DrawdownGuard, GuardConfig
from .signals import LOOKBACKS, panel_fractions
from .sizing import SizingConfig, apply_hysteresis, execution_step, signal_key, target_weights


@dataclass(frozen=True)
class RunConfig:
    sizing: SizingConfig = field(default_factory=SizingConfig)
    cost_per_side: float = 0.001
    funding_annual: float = 0.0     # charged on gross exposure when positive (futures only)
    guard: GuardConfig = field(default_factory=lambda: GuardConfig(enabled=False))
    lookbacks: tuple = LOOKBACKS


def build_weights(close: pd.DataFrame, member: pd.DataFrame, cfg: RunConfig, fractions=None) -> pd.DataFrame:
    fl, fs = fractions if fractions is not None else panel_fractions(close, cfg.lookbacks)
    member = member.reindex_like(close).fillna(False).astype(bool)
    tw = target_weights(close, fl, fs, member, cfg.sizing)
    key = signal_key(fl, fs, cfg.sizing.long_only)
    return apply_hysteresis(tw, key, member, cfg.sizing.rebalance_threshold)


def run(close: pd.DataFrame, weights: pd.DataFrame, cfg: RunConfig, low=None, high=None) -> pd.DataFrame:
    """Per-day net return, gross exposure, turnover, guard multiplier and worst intraday loss.
    Positions drift with prices between trades; trades follow `execution_step`, exactly like the bot."""
    ret = close.pct_change().fillna(0.0).to_numpy()
    W = weights.fillna(0.0).to_numpy()
    T, N = W.shape
    guard = DrawdownGuard(cfg.guard)
    a = np.zeros(N)                       # weights held during the current bar
    last = np.zeros(N)
    pending = 0.0                         # cost of trades executed at the previous close
    eq = 1.0
    rows = np.zeros((T, 5))
    adv_lo = adv_hi = None
    if low is not None and high is not None:
        pc = close.shift().to_numpy()
        adv_lo, adv_hi = np.nan_to_num(low.to_numpy() / pc - 1), np.nan_to_num(high.to_numpy() / pc - 1)
    fund = cfg.funding_annual / 365
    thr = cfg.sizing.rebalance_threshold
    for t in range(T):
        r = float(a @ ret[t])
        gross = float(np.abs(a).sum())
        gross_ret = r - fund * gross
        net = gross_ret - pending
        worst = np.nan
        if adv_lo is not None:
            worst = float(np.where(a >= 0, a * adv_lo[t], a * adv_hi[t]).sum())
        eq *= 1 + net
        drifted = a * (1 + ret[t]) / (1 + gross_ret) if gross_ret > -1 else np.zeros(N)
        mult = guard.update(eq)
        a, traded = execution_step(drifted, W[t] * mult, last, thr, reduce_only=np.abs(ret[t]) > MAX_DAILY_MOVE)
        last = W[t] * mult
        turn = float(np.abs(a - drifted).sum())
        pending = cfg.cost_per_side * turn
        rows[t] = (net, gross, turn, mult, worst)
    return pd.DataFrame(rows, index=weights.index, columns=["ret", "gross", "turnover", "guard", "worst_intraday"])


def stats(ret: pd.Series, periods: int = 365, start=None, end=None) -> dict:
    r = ret.loc[start:end]
    if len(r) < 30:
        return {}
    eq = (1 + r).cumprod()
    yrs = len(r) / periods
    vol = r.std() * np.sqrt(periods)
    dd = eq / eq.cummax().clip(lower=1.0) - 1
    return dict(cagr=eq.iloc[-1] ** (1 / yrs) - 1, vol=vol, sharpe=r.mean() * periods / vol if vol > 0 else 0.0,
                maxdd=dd.min(), worst_day=r.min(), final=eq.iloc[-1])
