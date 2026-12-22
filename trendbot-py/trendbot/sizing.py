"""Turn signal fractions into target portfolio weights (fractions of equity, signed)."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class SizingConfig:
    target_vol: float = 0.25        # annualised volatility of the fully invested book
    vol_window: int = 90
    periods_per_year: int = 365
    long_only: bool = True
    max_gross: float = 1.0          # cap on sum of |weights|; 1.0 means no leverage
    max_coin: float = 0.5           # cap on one coin's |weight|
    max_scale: float = 4.0          # cap on the volatility-targeting multiplier
    rebalance_threshold: float = 0.20


def coin_vol(close: pd.DataFrame, window: int, periods: int) -> pd.DataFrame:
    return close.pct_change().rolling(window).std() * np.sqrt(periods)


def base_weights(vol: pd.DataFrame, member: pd.DataFrame) -> pd.DataFrame:
    """Inverse-volatility weights over members; each row sums to 1 (0 if nobody is a member)."""
    ok = member & vol.notna() & (vol > 0)
    inv = (1.0 / vol).where(ok, 0.0)
    return inv.div(inv.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)


def target_weights(close: pd.DataFrame, frac_long: pd.DataFrame, frac_short: pd.DataFrame,
                   member: pd.DataFrame, cfg: SizingConfig) -> pd.DataFrame:
    """Weights decided at the close of each bar (before hysteresis)."""
    vol = coin_vol(close, cfg.vol_window, cfg.periods_per_year)
    base = base_weights(vol, member)
    ret = close.pct_change().fillna(0.0)
    # risk of the always-on book, so the scale does not blow up while signals are off
    full = (base.shift(1).fillna(0.0) * ret).sum(axis=1)
    sig = full.rolling(cfg.vol_window).std() * np.sqrt(cfg.periods_per_year)
    scale = (cfg.target_vol / sig).replace([np.inf, -np.inf], np.nan).clip(upper=cfg.max_scale).fillna(0.0)
    signal = frac_long if cfg.long_only else frac_long - frac_short
    # cap the size of a fully signalled coin first (as in the paper), then apply the signal fraction
    full_size = base.mul(scale, axis=0).clip(upper=cfg.max_coin)
    w = full_size * signal.reindex_like(base).fillna(0.0)
    gross = w.abs().sum(axis=1)
    shrink = (cfg.max_gross / gross).where(gross > cfg.max_gross, 1.0)
    return w.mul(shrink, axis=0)


def hysteresis_step(w, k_prev, m_prev, tgt, k, m, threshold):
    """One day of hysteresis on numpy rows: keep the held weight unless the signal or membership
    changed, nothing is held, or the target moved by more than `threshold` of the held weight."""
    upd = (k != k_prev) | (m != m_prev) | (w == 0) | (np.abs(tgt - w) > threshold * np.abs(w))
    return np.where(m, np.where(upd, tgt, w), 0.0)


def apply_hysteresis(target: pd.DataFrame, key: pd.DataFrame, member: pd.DataFrame, threshold: float) -> pd.DataFrame:
    """Hold the previous weight unless the signal changed, membership changed, or the target
    moved by more than `threshold` of the held weight. Cuts turnover from volatility noise."""
    tgt, k, m = target.to_numpy(float), key.to_numpy(float), member.to_numpy(bool)
    out = np.zeros_like(tgt)
    w = np.zeros(tgt.shape[1])
    pk = np.zeros(tgt.shape[1])
    pm = np.zeros(tgt.shape[1], bool)
    for t in range(len(tgt)):
        w = hysteresis_step(w, pk, pm, tgt[t], k[t], m[t], threshold)
        out[t], pk, pm = w, k[t], m[t]
    return pd.DataFrame(out, index=target.index, columns=target.columns)


def execution_step(actual, desired, last_desired, threshold, reduce_only=None):
    """Which positions to trade today. Trade a coin when its desired weight changed since the last
    execution, or the position drifted from the desired weight by more than `threshold` of it.
    A coin flagged in `reduce_only` (suspect price) may only shrink or close: never add, never flip.
    Shared by the backtest and the live bot so both trade identically. Returns (new_actual, traded_mask)."""
    traded = (desired != last_desired) | (np.abs(actual - desired) > threshold * np.abs(desired))
    target = desired
    if reduce_only is not None:
        capped = np.sign(actual) * np.minimum(np.abs(desired), np.abs(actual))
        capped = np.where(desired * actual > 0, capped, 0.0)
        target = np.where(reduce_only, capped, desired)
        traded = traded & ~(reduce_only & (target == actual))
    return np.where(traded, target, actual), traded


def signal_key(frac_long: pd.DataFrame, frac_short: pd.DataFrame, long_only: bool, n: int = 9) -> pd.DataFrame:
    k = (frac_long * n).round()
    if not long_only:
        k = k - (frac_short * n).round()
    return k
