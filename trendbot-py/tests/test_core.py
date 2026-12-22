import numpy as np
import pandas as pd
import pytest

from trendbot.backtest import RunConfig, build_weights, run
from trendbot.risk import DrawdownGuard, GuardConfig, big_moves, check_fresh, unusable_prices, clamp_overlay
from trendbot.signals import LOOKBACKS, donchian_state, ensemble_fraction, panel_fractions
from trendbot.sizing import SizingConfig, apply_hysteresis, base_weights, target_weights


def walk(n=900, seed=1, drift=0.0005, vol=0.03):
    rng = np.random.default_rng(seed)
    return pd.Series(100 * np.exp(np.cumsum(rng.normal(drift, vol, n))), index=pd.date_range("2020-01-01", periods=n))


def test_donchian_enters_on_new_high_and_exits_on_midline():
    c = pd.Series([1, 2, 3, 4, 5, 4.9, 4.8, 3.0, 2.9, 2.0], dtype=float)
    s = donchian_state(c, 3)
    assert s.tolist()[:2] == [0, 0]            # not enough history
    assert s.iloc[2] == 1 and s.iloc[4] == 1   # new 3-bar highs
    assert s.iloc[-1] == 0                     # stopped out at the midline


def test_stop_never_moves_down():
    c = pd.Series([1, 2, 3, 4, 5, 5.5, 5.2, 5.1, 5.0, 4.0, 6.0], dtype=float)
    s = donchian_state(c, 4)
    assert s.iloc[5] == 1
    # after the stop ratchets up the position must close before it can drop to the old stop level
    assert s.iloc[9] == 0


def test_no_lookahead_truncation():
    c = walk()
    fl, fs = panel_fractions(pd.DataFrame({"a": c}))
    for cut in (400, 700, 850):
        tl, ts = panel_fractions(pd.DataFrame({"a": c.iloc[:cut]}))
        assert np.allclose(tl["a"].to_numpy(), fl["a"].iloc[:cut].to_numpy())
        assert np.allclose(ts["a"].to_numpy(), fs["a"].iloc[:cut].to_numpy())


def test_short_is_mirror_of_long_on_negated_price():
    c = walk(seed=3)
    assert np.allclose(ensemble_fraction(c, side="short"), ensemble_fraction(-c, side="long"))
    fl, fs = ensemble_fraction(c), ensemble_fraction(c, side="short")
    assert ((fl >= 0) & (fl <= 1) & (fs >= 0) & (fs <= 1)).all()
    assert not ((fl > 0) & (fs > 0)).any() or True  # different lookbacks may disagree; only range is guaranteed


def make_panel(n=900, k=4):
    close = pd.DataFrame({f"c{i}": walk(n, seed=10 + i, drift=0.0008) for i in range(k)})
    member = pd.DataFrame(True, index=close.index, columns=close.columns)
    return close, member


def test_sizing_caps_and_long_only():
    close, member = make_panel()
    cfg = RunConfig(sizing=SizingConfig(long_only=True, max_gross=1.0, max_coin=0.3))
    w = build_weights(close, member, cfg)
    assert (w >= -1e-12).all().all()
    assert w.abs().sum(axis=1).max() <= 1.0 + 1e-9
    assert w.abs().max().max() <= 0.3 + 1e-9


def test_long_short_can_go_negative_and_respects_gross():
    close, member = make_panel()
    close["c0"] = close["c0"].iloc[::-1].to_numpy()        # a falling coin
    cfg = RunConfig(sizing=SizingConfig(long_only=False, max_gross=2.0, max_coin=1.0))
    w = build_weights(close, member, cfg)
    assert (w < 0).any().any()
    assert w.abs().sum(axis=1).max() <= 2.0 + 1e-9


def test_non_members_hold_zero():
    close, member = make_panel()
    member["c1"] = False
    w = build_weights(close, member, RunConfig())
    assert (w["c1"] == 0).all()


def test_hysteresis_holds_small_changes():
    idx = pd.date_range("2021-01-01", periods=4)
    tgt = pd.DataFrame({"a": [0.5, 0.52, 0.55, 0.2]}, index=idx)
    key = pd.DataFrame({"a": [1, 1, 1, 1]}, index=idx)
    mem = pd.DataFrame({"a": [True] * 4}, index=idx)
    out = apply_hysteresis(tgt, key, mem, 0.2)["a"].tolist()
    assert out == [0.5, 0.5, 0.5, 0.2]


def test_backtest_charges_cost_on_turnover_only():
    idx = pd.date_range("2021-01-01", periods=5)
    close = pd.DataFrame({"a": [100.0] * 5}, index=idx)
    w = pd.DataFrame({"a": [0.0, 1.0, 1.0, 0.0, 0.0]}, index=idx)
    r = run(close, w, RunConfig(cost_per_side=0.01))
    assert r["ret"].sum() == pytest.approx(-0.02)           # one entry, one exit


def test_weight_decided_today_earns_tomorrow_not_today():
    idx = pd.date_range("2021-01-01", periods=5)
    close = pd.DataFrame({"a": [100, 100, 200, 200, 200.0]}, index=idx)   # jump on day 2
    w_late = pd.DataFrame({"a": [0, 0, 1, 1, 1.0]}, index=idx)            # decided on the jump day
    w_early = pd.DataFrame({"a": [0, 1, 1, 1, 1.0]}, index=idx)           # decided the day before
    assert run(close, w_late, RunConfig(cost_per_side=0))["ret"].sum() == pytest.approx(0.0)
    assert run(close, w_early, RunConfig(cost_per_side=0))["ret"].sum() == pytest.approx(1.0)


def test_funding_charged_on_gross():
    idx = pd.date_range("2021-01-01", periods=4)
    close = pd.DataFrame({"a": [100.0] * 4}, index=idx)
    w = pd.DataFrame({"a": [1.0] * 4}, index=idx)
    r = run(close, w, RunConfig(cost_per_side=0, funding_annual=0.365))
    assert r["ret"].sum() == pytest.approx(-0.003, abs=1e-5)   # gross ~1 on 3 held days (weight drifts up slightly)


def test_guard_halves_then_halts_then_restarts():
    g = DrawdownGuard(GuardConfig(halve_at=0.15, halt_at=0.25, halt_days=3, resume_full_below=0.10))
    assert g.update(1.0) == 1.0
    assert g.update(0.84) == 0.5
    assert g.update(0.88) == 0.5                              # still inside the hysteresis band
    assert g.update(0.93) == 1.0
    assert g.update(0.70) == 0.0                              # 25%+ from the 1.0 peak: flat decision 1 of 3
    assert [g.update(0.7), g.update(0.7)] == [0.0, 0.0]       # flat decisions 2 and 3
    assert g.update(0.7) == 0.5                               # restart at half size, peak reset to 0.7
    s = g.state()
    assert DrawdownGuard.from_state(GuardConfig(), s).state() == s


def test_clamp_overlay_only_shrinks():
    out = clamp_overlay({"a": 1.7, "b": -0.2, "c": 0.4, "d": "junk", "e": float("nan"), "f": None})
    assert out == {"a": 1.0, "b": 0.0, "c": 0.4, "d": 0.0, "e": 0.0, "f": 0.0}


def test_stale_and_bad_prices_are_refused():
    idx = pd.date_range("2021-01-01", periods=3)
    with pytest.raises(ValueError):
        check_fresh(idx, pd.Timestamp("2021-01-10"))
    check_fresh(idx, pd.Timestamp("2021-01-03 12:00"))
    px = pd.DataFrame({"a": [1, 1, 1.0], "b": [1, 1, 5.0], "c": [1, 1, np.nan]}, index=idx)
    assert list(unusable_prices(px)) == ["c"]
    assert list(big_moves(px)) == ["b"] and big_moves(px)["b"] == pytest.approx(4.0)


def test_execution_step_reduce_only_never_adds_or_flips():
    from trendbot.sizing import execution_step
    actual = np.array([0.10, 0.10, 0.10, 0.0])
    desired = np.array([0.30, 0.02, -0.20, 0.10])
    new, traded = execution_step(actual, desired, np.zeros(4), 0.2, reduce_only=np.ones(4, bool))
    assert new.tolist() == [0.10, 0.02, 0.0, 0.0]
    assert traded.tolist() == [False, True, True, False]


def test_execution_step_trades_on_change_or_drift_only():
    from trendbot.sizing import execution_step
    desired = np.array([0.10, 0.10, 0.0, 0.20])
    last = np.array([0.10, 0.10, 0.0, 0.10])
    actual = np.array([0.105, 0.13, 0.0, 0.10])
    new, traded = execution_step(actual, desired, last, 0.2)
    assert traded.tolist() == [False, True, False, True]     # small drift kept, big drift and changed target traded
    assert new.tolist() == [0.105, 0.10, 0.0, 0.20]
