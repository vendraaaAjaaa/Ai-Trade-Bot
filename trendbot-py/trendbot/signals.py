"""Donchian trend signals (Zarattini, Pagani, Barbon 2025).

A long enters when the close equals the n-bar highest close and exits when the close falls to a
trailing stop at the channel midline; the stop only ratchets up. A short is the mirror image,
computed by running the same rule on the negated price series. Every value at bar t uses data up
to and including bar t only.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

LOOKBACKS = (5, 10, 20, 30, 60, 90, 150, 250, 360)


def donchian_state(close: pd.Series, n: int) -> pd.Series:
    """1.0 while the long rule is in a position, else 0.0."""
    hi = close.rolling(n).max()
    lo = close.rolling(n).min()
    up, mid, c = hi.to_numpy(), ((hi + lo) / 2).to_numpy(), close.to_numpy()
    out = np.zeros(len(c))
    inside, stop = False, -np.inf
    for i in range(len(c)):
        if np.isnan(up[i]) or np.isnan(c[i]):
            inside, stop = False, -np.inf
            continue
        if not inside:
            if c[i] >= up[i]:
                inside, stop = True, mid[i]
        elif c[i] <= stop:
            inside, stop = False, -np.inf
        else:
            stop = max(stop, mid[i])
        out[i] = 1.0 if inside else 0.0
    return pd.Series(out, index=close.index)


def ensemble_fraction(close: pd.Series, lookbacks=LOOKBACKS, side: str = "long") -> pd.Series:
    """Share of the lookbacks that are in a position, between 0 and 1."""
    if side not in ("long", "short"):
        raise ValueError("side must be 'long' or 'short'")
    x = close if side == "long" else -close
    return sum(donchian_state(x, n) for n in lookbacks) / len(lookbacks)


def panel_fractions(close: pd.DataFrame, lookbacks=LOOKBACKS):
    """(long, short) DataFrames of ensemble fractions, one column per coin."""
    long = pd.DataFrame({c: ensemble_fraction(close[c], lookbacks, "long") for c in close})
    short = pd.DataFrame({c: ensemble_fraction(close[c], lookbacks, "short") for c in close})
    return long, short
