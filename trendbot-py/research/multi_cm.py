"""Multi-coin portfolio on a point-in-time universe (Coin Metrics, top-N by market cap, includes dead coins)."""
import sys, os, warnings, itertools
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
px = px.loc["2013-01-01":]; cap = cap.reindex_like(px)
START, END = "2016-01-01", "2026-05-23"
px, cap = px.loc[:END], cap.loc[:END]
fr = panel_fractions(px.ffill(limit=3))         # fill tiny holes only
ret_px = px.ffill(limit=3)

def member_n(n): return top_n_by_cap(cap, px, n)
m10 = member_n(10)
for d in ["2016-06-01", "2018-06-01", "2021-06-01", "2023-06-01", "2026-01-01"]:
    print(d, list(m10.columns[m10.loc[d]]))
print("coins ever in top-10:", int(m10.any().sum()), "| delisted/ended before 2026-05:", [c for c in m10.columns[m10.any()] if px[c].last_valid_index() < pd.Timestamp("2026-05-01")])

def go(member, sz, cost=0.001, funding=0.0, guard=False, label="", frac=fr):
    cfg = RunConfig(sizing=sz, cost_per_side=cost, funding_annual=funding, guard=GuardConfig(enabled=guard))
    w = build_weights(ret_px, member, cfg, fractions=frac)
    r = run(ret_px, w, cfg)
    out = dict(label=label)
    for nm, a, b in [("full", START, END), ("2016-21", START, "2021-12-31"), ("2022-26", "2022-01-01", END)]:
        s = stats(r["ret"], 365, a, b)
        out.update({f"{nm} cagr": s["cagr"], f"{nm} sharpe": s["sharpe"]})
        if nm == "full": out.update(vol=s["vol"], maxdd=s["maxdd"], worst=s["worst_day"], final=s["final"])
    rr = r.loc[START:END]
    out.update(gross=rr.gross.mean(), turn_yr=rr.turnover.sum() / (len(rr) / 365))
    return out

rows = []
# benchmarks
btc_only = pd.DataFrame(False, index=px.index, columns=px.columns); btc_only["btc"] = True
spot = SizingConfig(long_only=True, max_gross=1.0, max_coin=0.5, target_vol=0.25)
rows.append(go(btc_only, SizingConfig(long_only=True, max_gross=1.0, max_coin=1.0, target_vol=0.25), label="BTC saja, tren, spot"))
# equal-weight buy&hold top10, daily rebalanced
bh = RunConfig(sizing=SizingConfig(), cost_per_side=0.001)
w_bh = (m10 & ret_px.notna()).astype(float); w_bh = w_bh.div(w_bh.sum(axis=1).replace(0, np.nan), axis=0).fillna(0)
r_bh = run(ret_px, w_bh, bh)
s = stats(r_bh["ret"], 365, START, END); s1 = stats(r_bh["ret"], 365, START, "2021-12-31"); s2 = stats(r_bh["ret"], 365, "2022-01-01", END)
rows.append(dict(label="Beli-dan-tahan top-10 (bobot sama)", **{"full cagr": s["cagr"], "full sharpe": s["sharpe"], "2016-21 cagr": s1["cagr"], "2016-21 sharpe": s1["sharpe"], "2022-26 cagr": s2["cagr"], "2022-26 sharpe": s2["sharpe"], "vol": s["vol"], "maxdd": s["maxdd"], "worst": s["worst_day"], "final": s["final"], "gross": r_bh.gross.mean(), "turn_yr": r_bh.turnover.sum() / (len(r_bh) / 365)}))
rows.append(go(m10, spot, label="Spot, long-only, top-10, 1x"))
rows.append(go(m10, spot, cost=0.0025, label="  idem, biaya 0,25%/sisi"))
for tv in (0.15, 0.25, 0.40):
    sz = SizingConfig(long_only=False, max_gross=3.0, max_coin=1.5, target_vol=tv)
    rows.append(go(m10, sz, funding=0.10, label=f"Futures long/short, vol target {tv:.0%}, maks 3x"))
sz25 = SizingConfig(long_only=False, max_gross=3.0, max_coin=1.5, target_vol=0.25)
rows.append(go(m10, sz25, cost=0.0025, funding=0.10, label="  idem 25%, biaya 0,25%/sisi"))
rows.append(go(m10, sz25, funding=0.25, label="  idem 25%, funding 25%/th"))
rows.append(go(m10, sz25, funding=0.10, guard=True, label="  idem 25%, + pengaman drawdown"))
rows.append(go(m10, SizingConfig(long_only=True, max_gross=2.0, max_coin=1.0, target_vol=0.25), funding=0.10, label="Futures long-only 25%, maks 2x"))
rows.append(go(member_n(5), sz25, funding=0.10, label="Futures L/S 25%, top-5"))
rows.append(go(member_n(20), sz25, funding=0.10, label="Futures L/S 25%, top-20"))
df = pd.DataFrame(rows).set_index("label")
pd.set_option("display.width", 250, "display.max_columns", 30)
fmt = df.copy()
for c in fmt.columns:
    if "cagr" in c or c in ("vol", "maxdd", "worst"): fmt[c] = (df[c] * 100).round(1)
    elif "sharpe" in c: fmt[c] = df[c].round(2)
    elif c in ("final", "gross", "turn_yr"): fmt[c] = df[c].round(2)
print(fmt.to_string())
df.to_csv(os.path.join(SP, "out_multi_cm.csv"))
