"""One daily step of the bot: data checks -> signals -> risk -> overlay -> paper execution -> state."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .config import BotConfig
from .overlay import NullOverlay, Overlay
from .paper import PaperBroker, Trade
from .risk import DrawdownGuard, big_moves, check_fresh, clamp_overlay, unusable_prices
from .signals import panel_fractions
from .sizing import apply_hysteresis, execution_step, hysteresis_step, signal_key, target_weights


@dataclass
class StepResult:
    state: dict
    day: str
    ran: bool
    trades: list[Trade] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    equity: float = 0.0
    drawdown: float = 0.0
    guard_mult: float = 1.0
    rows: list[dict] = field(default_factory=list)


def model_targets(close: pd.DataFrame, cfg: BotConfig, prev: dict | None):
    """Model weights for the last bar, the new model state, and per-coin diagnostics."""
    fl, fs = panel_fractions(close)
    member = close.notna() & (close.notna().cumsum() >= cfg.min_history_days)
    sz = cfg.sizing()
    tw = target_weights(close, fl, fs, member, sz)
    key = signal_key(fl, fs, sz.long_only)
    if prev is None:                                   # first run: replay history to warm up the hysteresis
        w = apply_hysteresis(tw, key, member, sz.rebalance_threshold).iloc[-1]
    else:
        cols = list(close.columns)
        w0 = np.array([prev["w"].get(c, 0.0) for c in cols])
        k0 = np.array([prev["k"].get(c, 0.0) for c in cols])
        m0 = np.array([prev["m"].get(c, False) for c in cols], bool)
        w = pd.Series(hysteresis_step(w0, k0, m0, tw.iloc[-1].to_numpy(), key.iloc[-1].to_numpy(),
                                      member.iloc[-1].to_numpy(), sz.rebalance_threshold), index=cols)
    model = {"w": {c: float(w[c]) for c in w.index}, "k": {c: float(key.iloc[-1][c]) for c in w.index},
             "m": {c: bool(member.iloc[-1][c]) for c in w.index}}
    diag = pd.DataFrame({"long": fl.iloc[-1], "short": fs.iloc[-1], "target": tw.iloc[-1], "model": w})
    return w, model, diag


def step(close: pd.DataFrame, cfg: BotConfig, state: dict | None, now: pd.Timestamp,
         overlay: Overlay | None = None) -> StepResult:
    """Run one day. `close` holds closed daily bars only, one column per configured symbol.
    Running twice for the same bar does nothing the second time."""
    overlay = overlay or NullOverlay()
    check_fresh(close.index, now, cfg.max_data_age_days)
    day = close.index[-1]
    day_s = str(day.date())
    if state and state.get("last_bar") == day_s:
        return StepResult(state, day_s, ran=False)
    missing = [s for s in cfg.symbols if s not in close.columns]
    if missing:
        raise ValueError(f"data tidak memuat: {missing}")
    close = close[cfg.symbols]
    broker = PaperBroker(cfg.start_equity, cfg.fee_per_side, (state or {}).get("broker"))
    unusable = unusable_prices(close)
    held_bad = [s for s in unusable if broker.units.get(s)]
    if held_bad:                                        # cannot value the account: do not trade, keep state
        return StepResult(state or {}, day_s, ran=False,
                          warnings=[f"{s}: harga posisi yang dipegang {unusable[s]}" for s in held_bad])
    warnings = [f"{s}: harga {why}, koin dilewati hari ini" for s, why in unusable.items()]
    if unusable:
        close = close.copy()
        close.loc[day, list(unusable)] = np.nan
    suspect = big_moves(close)
    warnings += [f"{s}: bergerak {m:+.0%} dalam sehari, hari ini hanya boleh dikurangi atau ditutup; cek harganya"
                 for s, m in suspect.items()]
    prices = {s: float(close.iloc[-1][s]) for s in cfg.symbols if pd.notna(close.iloc[-1][s])}
    if state and cfg.market == "futures" and cfg.funding_annual:
        gap = max(1, (day - pd.Timestamp(state["last_bar"])).days)
        broker.charge_funding(prices, cfg.funding_annual, gap)
    equity = broker.equity(prices)
    guard = DrawdownGuard.from_state(cfg.guard, state["guard"]) if state else DrawdownGuard(cfg.guard, cfg.start_equity)
    mult = guard.update(equity)
    w, model, diag = model_targets(close, cfg, (state or {}).get("model"))
    ov = clamp_overlay(overlay.multipliers(day.date(), cfg.symbols, {s: float(w[s]) for s in cfg.symbols if w[s] != 0}))
    final = {s: float(w[s]) * mult * min(1.0, ov.get(s, 1.0)) for s in cfg.symbols if s in prices}
    cols = list(cfg.symbols)
    desired = np.array([final.get(s, 0.0) for s in cols])
    actual = np.array([broker.units.get(s, 0.0) * prices[s] / equity if s in prices and equity > 0 else 0.0 for s in cols])
    last = np.array([((state or {}).get("exec") or {}).get(s, 0.0) for s in cols])
    target, traded = execution_step(actual, desired, last, cfg.rebalance_threshold,
                                    reduce_only=np.array([s in suspect for s in cols]))
    trades = broker.rebalance({s: float(v) for s, v in zip(cols, target) if s in prices}, prices, cfg.min_trade_frac,
                              only={s for s, t in zip(cols, traded) if t})
    new_state = {"last_bar": day_s, "model": model, "guard": guard.state(), "broker": broker.state(),
                 "exec": {s: float(d) for s, d in zip(cols, desired)}}
    eq_after = broker.equity(prices)
    rows = [dict(symbol=s, long=float(diag.loc[s, "long"]), short=float(diag.loc[s, "short"]), weight=float(w[s]),
                 held=broker.units.get(s, 0.0) * prices.get(s, 0.0) / eq_after if eq_after else 0.0) for s in cfg.symbols]
    return StepResult(new_state, day_s, True, trades, warnings, eq_after, 1 - eq_after / guard.peak if guard.peak else 0.0, mult, rows)


def load_state(path: str) -> dict | None:
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def save_state(path: str, state: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, path)                               # atomic: a crash never leaves a half-written state


def append_log(path: str, r: StepResult) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a") as f:
        if new:
            f.write("date,equity,drawdown,guard_mult,n_trades,fees_paid\n")
        f.write(f"{r.day},{r.equity:.2f},{r.drawdown:.4f},{r.guard_mult:g},{len(r.trades)},{r.state['broker']['fees']:.2f}\n")


def simulate(close: pd.DataFrame, cfg: BotConfig, start: str, overlay: Overlay | None = None) -> pd.DataFrame:
    """Replay the daily step over history (no files). Equity is measured after each day's rebalance."""
    state, rows = None, []
    for d in close.loc[start:].index:
        r = step(close.loc[:d].tail(cfg.history_days), cfg, state, d + pd.Timedelta(hours=1), overlay)
        if r.ran:
            state = r.state
            rows.append((d, r.equity, r.guard_mult, len(r.trades)))
    return pd.DataFrame(rows, columns=["date", "equity", "guard", "n_trades"]).set_index("date")
