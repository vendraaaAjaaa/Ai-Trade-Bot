"""Per-coin and small-portfolio results on the Binance daily panel (SOL included), plus yearly returns and intraday risk."""
import sys, os, warnings
warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, pandas as pd
from trendbot.backtest import RunConfig, build_weights, run, stats
from trendbot.data import load_binance_panel, load_coinmetrics, top_n_by_cap
from trendbot.risk import GuardConfig
from trendbot.signals import panel_fractions
from trendbot.sizing import SizingConfig

SP = sys.argv[1]
bn = load_binance_panel(os.path.join(SP, "data/top100/r/top100-crypto-analysis.csv"))
close, high, low = bn["close"].ffill(limit=3), bn["high"], bn["low"]
fr = panel_fractions(close)
names = ["BTC", "ETH", "SOL", "BNB", "XRP", "ADA", "DOGE", "LINK", "DOT", "LTC", "TRX", "ATOM"]
cols = [n + "USDT" for n in names]

def one(coin, long_only=True):
    m = pd.DataFrame(False, index=close.index, columns=close.columns); m[coin] = True
    sz = SizingConfig(long_only=long_only, max_gross=1.0 if long_only else 2.0, max_coin=1.0 if long_only else 2.0, target_vol=0.25)
    cfg = RunConfig(sizing=sz, cost_per_side=0.001, funding_annual=0.0 if long_only else 0.10)
    r = run(close, build_weights(close, m, cfg, fractions=fr), cfg)
    s0 = close[coin].first_valid_index() + pd.Timedelta(days=100)
    return r["ret"].loc[s0:], s0

print("PER COIN (cost 0.10%/side; trend = Donchian ensemble, vol target 25%; coin's own history from 100 days after listing)")
rows = []
for c in cols:
    rl, s0 = one(c, True); rs, _ = one(c, False)
    bh = close[c].pct_change().loc[s0:].fillna(0)
    sl, ss, sb = stats(rl), stats(rs), stats(bh)
    rows.append((c[:-4], str(s0.date()), f"{sb['cagr']:.0%}", f"{sb['sharpe']:.2f}", f"{sb['maxdd']:.0%}", f"{sl['cagr']:.0%}", f"{sl['sharpe']:.2f}", f"{sl['maxdd']:.0%}", f"{ss['sharpe']:.2f}", f"{ss['maxdd']:.0%}"))
print(pd.DataFrame(rows, columns=["coin", "from", "B&H cagr", "B&H sharpe", "B&H dd", "trend-L cagr", "L sharpe", "L dd", "L/S sharpe", "L/S dd"]).to_string(index=False))

# portfolios of the named coins, 2021-2025 (SOL listed 2020-08)
START = "2021-01-01"
def port(cols_, long_only, tv, gross, label, guard=False, funding=0.0):
    m = pd.DataFrame(False, index=close.index, columns=close.columns)
    for c in cols_: m[c] = close[c].notna()
    sz = SizingConfig(long_only=long_only, max_gross=gross, max_coin=0.5 * gross, target_vol=tv)
    cfg = RunConfig(sizing=sz, cost_per_side=0.001, funding_annual=funding, guard=GuardConfig(enabled=guard))
    w = build_weights(close, m, cfg, fractions=fr)
    r = run(close, w, cfg, low=low, high=high)
    rr = r.loc[START:]
    s = stats(rr["ret"])
    yearly = ((1 + rr["ret"]).groupby(rr.index.year).prod() - 1) * 100
    return dict(label=label, cagr=s["cagr"], vol=s["vol"], sharpe=s["sharpe"], maxdd=s["maxdd"], worst_day=s["worst_day"],
                worst_intraday=rr.worst_intraday.min(), gross=rr.gross.mean(), **{str(y): round(v, 1) for y, v in yearly.items()})
rows = [port(cols, True, 0.25, 1.0, "Spot long-only, 12 koin"),
        port([c for c in cols if c != "SOLUSDT"], True, 0.25, 1.0, "Spot long-only, tanpa SOL"),
        port(cols, False, 0.25, 3.0, "Futures long/short 25%, 12 koin", funding=0.10),
        port(cols, False, 0.40, 3.0, "Futures long/short 40%, 12 koin", funding=0.10),
        port(cols, True, 0.25, 2.0, "Futures long-only 25%, 12 koin", funding=0.10)]
bh = close[cols].pct_change().loc[START:].fillna(0).mean(axis=1)
sb = stats(bh); rows.append(dict(label="Beli-dan-tahan 12 koin (bobot sama)", cagr=sb["cagr"], vol=sb["vol"], sharpe=sb["sharpe"], maxdd=sb["maxdd"], worst_day=sb["worst_day"],
          **{str(y): round(v, 1) for y, v in (((1 + bh).groupby(bh.index.year).prod() - 1) * 100).items()}))
df = pd.DataFrame(rows).set_index("label")
for c in ["cagr", "vol", "maxdd", "worst_day", "worst_intraday"]: df[c] = (df[c] * 100).round(1)
df["sharpe"] = df["sharpe"].round(2); df["gross"] = df["gross"].round(2)
pd.set_option("display.width", 250, "display.max_columns", 30)
print("\nPORTFOLIOS 2021-01..2025-08 (Binance panel, survivors only)"); print(df.to_string())
# latest signals
fl, fs = fr
print("\nlatest long/short fraction per coin on", close.index[-1].date()); print(pd.DataFrame({"long": fl.iloc[-1][cols].round(2), "short": fs.iloc[-1][cols].round(2)}).T.to_string())
