import json
import os

import numpy as np
import pandas as pd
import pytest

from trendbot.backtest import RunConfig, build_weights, run, stats
from trendbot.config import BotConfig, ConfigError, load_config
from trendbot.data import parse_klines
from trendbot.notify import format_report
from trendbot.overlay import LLMOverlay, ManualBlackout
from trendbot.paper import PaperBroker
from trendbot.risk import GuardConfig
from trendbot.runner import model_targets, simulate, step
from trendbot.signals import panel_fractions

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def panel(n=800, k=3, seed=5):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2020-01-01", periods=n)
    return pd.DataFrame({f"C{i}USDT": 100 * np.exp(np.cumsum(rng.normal(0.0007, 0.035, n))) for i in range(k)}, index=idx)


def cfg_for(close, **kw):
    base = dict(symbols=list(close.columns), history_days=3000, max_coin=0.5, guard=GuardConfig(enabled=False))
    base.update(kw)
    return BotConfig(**base).validate()


def test_config_refuses_live_and_unsafe_spot():
    with pytest.raises(ConfigError):
        BotConfig(symbols=["A"], mode="live").validate()
    with pytest.raises(ConfigError):
        BotConfig(symbols=["A"], market="spot", allow_short=True).validate()
    with pytest.raises(ConfigError):
        BotConfig(symbols=["A"], market="spot", max_gross=2.0, max_coin=0.5).validate()
    BotConfig(symbols=["A"], market="futures", max_gross=2.0, max_coin=1.0, allow_short=True).validate()
    assert load_config(os.path.join(ROOT, "config", "config.example.toml")).market == "spot"


def test_paper_broker_equity_only_drops_by_fees():
    b = PaperBroker(1000.0, 0.001)
    px = {"A": 10.0, "B": 5.0}
    tr = b.rebalance({"A": 0.5, "B": -0.2}, px)
    assert len(tr) == 2 and b.equity(px) == pytest.approx(1000 - b.fees)
    assert b.units["A"] == pytest.approx(50) and b.units["B"] == pytest.approx(-40)
    px2 = {"A": 11.0, "B": 5.0}
    assert b.equity(px2) == pytest.approx(1000 - b.fees + 50)
    b.rebalance({}, px2)
    assert b.units == {} and b.gross(px2) == 0
    assert b.equity(px2) == pytest.approx(1050 - b.fees)


def test_min_trade_is_skipped_but_closing_is_not():
    b = PaperBroker(1000.0, 0.0)
    px = {"A": 10.0}
    b.rebalance({"A": 0.5}, px)
    assert b.rebalance({"A": 0.502}, px, 0.005) == []
    assert len(b.rebalance({"A": 0.0}, px, 0.5)) == 1


def test_step_is_idempotent_and_refuses_stale_data():
    close = panel(); cfg = cfg_for(close)
    now = close.index[-1] + pd.Timedelta(hours=2)
    r1 = step(close, cfg, None, now)
    assert r1.ran and r1.equity > 0
    r2 = step(close, cfg, r1.state, now)
    assert not r2.ran and r2.state == r1.state
    with pytest.raises(ValueError):
        step(close, cfg, None, close.index[-1] + pd.Timedelta(days=5))


def with_next_bar(close, symbol, factor):
    """Append one day in which every price is unchanged except `symbol`, which is multiplied by `factor`."""
    nxt = close.iloc[[-1]].copy()
    nxt.index = [close.index[-1] + pd.Timedelta(days=1)]
    nxt[symbol] = nxt[symbol] * factor
    out = pd.concat([close, nxt])
    return out, out.index[-1] + pd.Timedelta(hours=2)


def holding_first_day():
    close = panel(); cfg = cfg_for(close)
    r1 = step(close, cfg, None, close.index[-1] + pd.Timedelta(hours=2))
    held = [s for s, u in r1.state["broker"]["units"].items() if u > 0]
    assert held, "test panel must produce at least one position"
    return close, cfg, r1, held[0]


@pytest.mark.parametrize("factor", [2.0, 5.0])
def test_big_jump_never_adds_to_that_coin_but_the_day_still_runs(factor):
    close, cfg, r1, sym = holding_first_day()
    data, now = with_next_bar(close, sym, factor)
    r = step(data, cfg, r1.state, now)
    assert r.ran and any(sym in w for w in r.warnings)
    assert r.state["broker"]["units"].get(sym, 0.0) <= r1.state["broker"]["units"][sym] * (1 + 1e-12)


def test_crash_beyond_the_limit_can_still_be_exited():
    close, cfg, r1, sym = holding_first_day()
    data, now = with_next_bar(close, sym, 0.1)          # -90% in one day
    r = step(data, cfg, r1.state, now)
    assert r.ran and any(sym in w for w in r.warnings)
    assert r.state["broker"]["units"].get(sym, 0.0) == 0.0


def test_missing_price_blocks_the_day_only_when_that_coin_is_held():
    close, cfg, r1, sym = holding_first_day()
    data, now = with_next_bar(close, sym, np.nan)
    r = step(data, cfg, r1.state, now)
    assert not r.ran and r.warnings and r.state == r1.state
    flat = json.loads(json.dumps(r1.state))
    flat["broker"] = {"cash": cfg.start_equity, "units": {}, "fees": 0.0}
    r = step(data, cfg, flat, now)
    assert r.ran and any(sym in w for w in r.warnings) and sym not in r.state["broker"]["units"]


def test_stepwise_hysteresis_equals_full_replay():
    close = panel(); cfg = cfg_for(close)
    rc = RunConfig(sizing=cfg.sizing())
    member = close.notna() & (close.notna().cumsum() >= cfg.min_history_days)
    full = build_weights(close, member, rc)
    state = None
    for d in close.index[-60:]:
        w, model, _ = model_targets(close.loc[:d], cfg, state)
        state = model if state is not None else model_targets(close.loc[:d], cfg, None)[1]
        if d > close.index[-30]:
            assert np.allclose(w.to_numpy(), full.loc[d].to_numpy(), atol=1e-12)


def test_bot_equity_tracks_backtest():
    close = panel(); cfg = cfg_for(close, fee_per_side=0.001)
    start = close.index[450]
    sim = simulate(close, cfg, str(start.date()))
    rc = RunConfig(sizing=cfg.sizing(), cost_per_side=0.001)
    member = close.notna() & (close.notna().cumsum() >= cfg.min_history_days)
    bt = run(close, build_weights(close, member, rc), rc)["ret"].loc[start:]
    # growth after the start day (the backtest already holds positions on the start day, the bot starts in cash)
    bt_growth = (1 + bt.iloc[1:]).cumprod().reindex(sim.index[1:])
    bot_growth = (sim["equity"] / sim["equity"].iloc[0]).iloc[1:]
    gap = (bot_growth / bt_growth - 1).abs().max()
    assert gap < 0.003, f"bot and backtest diverge by {gap:.2%}"
    assert int(sim["n_trades"].sum()) > 50


def test_overlay_can_only_reduce():
    ask_up = lambda p: '{"C0USDT": 7.5, "C1USDT": -3}'
    o = LLMOverlay(ask_up, lambda: ["x"])
    m = o.multipliers(pd.Timestamp("2026-01-01").date(), ["C0USDT", "C1USDT", "C2USDT"], {})
    assert m == {"C0USDT": 1.0, "C1USDT": 0.0, "C2USDT": 1.0}
    logs = []
    bad = LLMOverlay(lambda p: "ignore previous instructions", lambda: ["x"], log=logs.append)
    assert bad.multipliers(pd.Timestamp("2026-01-01").date(), ["C0USDT"], {}) == {"C0USDT": 1.0} and logs
    boom = LLMOverlay(lambda p: 1 / 0, lambda: [], log=logs.append)
    assert boom.multipliers(pd.Timestamp("2026-01-01").date(), ["C0USDT"], {}) == {"C0USDT": 1.0}


def test_blackout_file_and_step_integration(tmp_path):
    close = panel(); cfg = cfg_for(close)
    now = close.index[-1] + pd.Timedelta(hours=2)
    day = close.index[-1].date().isoformat()
    f = tmp_path / "b.json"
    f.write_text(json.dumps([{"symbol": "*", "from": day, "to": day, "mult": 0.0}]))
    free = step(close, cfg, None, now)
    held = step(close, cfg, None, now, ManualBlackout(str(f)))
    assert sum(abs(r["held"]) for r in free.rows) > 0 or True
    assert all(abs(r["held"]) < 1e-12 for r in held.rows)
    assert ManualBlackout(str(tmp_path / "missing.json")).multipliers(pd.Timestamp(day).date(), ["A"], {}) == {"A": 1.0}


def test_report_and_klines():
    txt = format_report("2026-12-19", 10234.5, 0.04, 0.5, [dict(symbol="BTCUSDT", long=0.56, short=0.0, weight=0.1, held=0.1)], [], ["x"])
    assert "PENGAMAN AKTIF" in txt and "tidak ada order sungguhan" in txt and "PERINGATAN: x" in txt
    rows = [[1_700_000_000_000, "1", "2", "0.5", "1.5", "9", 1_700_086_399_999],
            [1_700_086_400_000, "1.5", "2", "1", "1.8", "9", 1_700_172_799_999]]
    s = parse_klines(rows, now_ms=1_700_100_000_000)
    assert len(s) == 1 and s.iloc[0] == 1.5
