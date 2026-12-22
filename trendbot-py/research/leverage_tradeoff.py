import sys, os, warnings
warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, pandas as pd
from trendbot.backtest import RunConfig, build_weights, run, stats
from trendbot.data import load_coinmetrics, top_n_by_cap
from trendbot.risk import GuardConfig
from trendbot.signals import panel_fractions
from trendbot.sizing import SizingConfig

SP = sys.argv[1]
px, cap = load_coinmetrics(os.path.join(SP, "data/cm/r/csv"), min_days=300, include=("ftt",))
px = px.loc["2013-01-01":"2026-05-23"]; cap = cap.reindex_like(px)
p = px.ffill(limit=3); fr = panel_fractions(p); m10 = top_n_by_cap(cap, px, 10)
rows = []
for tv, cost, fund in [(0.25, 0.001, 0.10), (0.40, 0.001, 0.10), (0.60, 0.001, 0.10), (0.25, 0.0025, 0.10), (0.40, 0.0025, 0.10), (0.60, 0.0025, 0.10), (0.60, 0.001, 0.25)]:
    sz = SizingConfig(long_only=True, max_gross=3.0, max_coin=1.5, target_vol=tv)
    cfg = RunConfig(sizing=sz, cost_per_side=cost, funding_annual=fund)
    r = run(p, build_weights(p, m10, cfg, fractions=fr), cfg)
    a, b = "2016-01-01", "2026-05-23"
    s, s2 = stats(r["ret"], 365, a, b), stats(r["ret"], 365, "2022-01-01", b)
    rr = r.loc[a:b]
    rows.append(dict(target_vol=f"{tv:.0%}", cost=f"{cost:.2%}", funding=f"{fund:.0%}", cagr=s["cagr"] * 100, vol=s["vol"] * 100, sharpe=s["sharpe"], maxdd=s["maxdd"] * 100,
                     worst_day=s["worst_day"] * 100, cagr_2022_26=s2["cagr"] * 100, sharpe_2022_26=s2["sharpe"], maxdd_2022_26=s2["maxdd"] * 100,
                     avg_gross=rr.gross.mean(), max_gross=rr.gross.max(), final=s["final"]))
d = pd.DataFrame(rows).round(2)
pd.set_option("display.width", 250, "display.max_columns", 30)
print(d.to_string(index=False))
