import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np, pandas as pd
from trendbot.data import load_binance_panel, load_coinmetrics, validate_panel

SP = sys.argv[1]
bn = load_binance_panel(os.path.join(SP, "data/top100/r/top100-crypto-analysis.csv"))
c = bn["close"]
print("BINANCE PANEL", c.shape, c.index.min().date(), c.index.max().date())
bad_ohlc = ((bn["high"] < bn["low"]) | (bn["close"] > bn["high"] * 1.0000001) | (bn["close"] < bn["low"] * 0.9999999)).sum().sum()
print("bad OHLC rows:", int(bad_ohlc), "| validate:", {k: (v if not isinstance(v, dict) else dict(list(v.items())[:12])) for k, v in validate_panel(c).items()})
first = c.apply(lambda s: s.first_valid_index()); last = c.apply(lambda s: s.last_valid_index())
print("symbols ending before 2025-07-01 (delisted or dropped):", sorted(last[last < "2025-07-01"].index.tolist()))
print("symbols with <3y history:", int((c.notna().sum() < 1095).sum()), "of", c.shape[1])
want = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "ADAUSDT", "DOGEUSDT", "AVAXUSDT", "LINKUSDT", "DOTUSDT", "LTCUSDT", "TRXUSDT", "ATOMUSDT", "NEARUSDT", "UNIUSDT", "MATICUSDT", "SUIUSDT", "APTUSDT", "ARBUSDT", "OPUSDT"]
print({w: (str(first[w].date()) if w in c else None) for w in want})

# independent cross-check against Coin Metrics
px, cap = load_coinmetrics(os.path.join(SP, "data/cm/r/csv"), min_days=300, include=("ftt",))
print("\nCOIN METRICS", px.shape, px.index.min().date(), px.index.max().date())
for sym in ["ETH", "BNB", "XRP", "ADA", "DOGE", "LINK", "LTC", "DOT", "TRX", "UNI", "ICP"]:
    a, b = c.get(sym + "USDT"), px.get(sym.lower())
    if a is None or b is None: print(sym, "missing"); continue
    j = pd.concat([a, b], axis=1, keys=["bn", "cm"]).dropna()
    r = j.pct_change().dropna()
    lvl = (j.bn / j.cm - 1).abs().median()
    cors = {k: round(r.bn.corr(r.cm.shift(k)), 3) for k in (-1, 0, 1)}
    print(f"{sym}: overlap {len(j)}d, median |level diff| {lvl:.2%}, return corr by shift {cors}")
btc = pd.read_parquet(os.path.join(SP, "data/btc_d.parquet"))["close"]
j = pd.concat([c["BTCUSDT"], btc], axis=1, keys=["bn", "bitstamp"]).dropna()
r = j.pct_change().dropna()
print(f"BTC vs Bitstamp: median |level diff| {(j.bn/j.bitstamp-1).abs().median():.3%}, return corr {r.bn.corr(r.bitstamp):.4f}")
