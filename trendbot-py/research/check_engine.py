"""Regression: the package engine must reproduce the earlier standalone BTC results."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pandas as pd
from trendbot.backtest import RunConfig, build_weights, run, stats
from trendbot.sizing import SizingConfig

SP = sys.argv[1]
d = pd.read_parquet(os.path.join(SP, "data/btc_d.parquet")).loc[:"2026-12-14"]
close = d[["close"]].rename(columns={"close": "BTC"})
member = pd.DataFrame(True, index=close.index, columns=close.columns)
sz = SizingConfig(target_vol=0.25, long_only=True, max_gross=1.0, max_coin=1.0)
for cost, a, b in [(0.0, "2015-01-01", "2025-03-19"), (0.0035, "2015-01-01", None), (0.0035, "2015-01-01", "2020-12-31"), (0.0035, "2021-01-01", None)]:
    cfg = RunConfig(sizing=sz, cost_per_side=cost)
    w = build_weights(close, member, cfg)
    r = run(close, w, cfg)
    s = stats(r["ret"], 365, a, b)
    print(f"cost {cost:.2%} {a}..{b or 'end'}: CAGR {s['cagr']:.1%} vol {s['vol']:.1%} sharpe {s['sharpe']:.2f} maxdd {s['maxdd']:.1%}")
print("expected earlier: no cost 2015..2025-03-19 sharpe 1.64 cagr 29.9% maxdd -18.5%; 0.35% full: 22% / 1.31 / -21%; 2015-20: 1.97; 2021+: 0.46")
