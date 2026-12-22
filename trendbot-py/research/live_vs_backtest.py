"""Run the bot step by step on real data (1000-day window, as live) and compare with the full-history backtest."""
import sys, os, warnings
warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pandas as pd
from trendbot.backtest import RunConfig, build_weights, run
from trendbot.config import BotConfig
from trendbot.data import load_binance_panel
from trendbot.risk import GuardConfig
from trendbot.runner import simulate

SP = sys.argv[1]
close = load_binance_panel(os.path.join(SP, "data/top100/r/top100-crypto-analysis.csv"))["close"].ffill(limit=3)
syms = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "ADAUSDT", "DOGEUSDT", "LINKUSDT", "LTCUSDT", "TRXUSDT"]
c = close[syms]
cfg = BotConfig(symbols=syms, history_days=1000, guard=GuardConfig(enabled=False), fee_per_side=0.001).validate()
start = "2024-01-01"
sim = simulate(c, cfg, start)
rc = RunConfig(sizing=cfg.sizing(), cost_per_side=0.001)
member = c.notna() & (c.notna().cumsum() >= cfg.min_history_days)
r = run(c, build_weights(c, member, rc), rc)["ret"].loc[start:]
bt_g = (1 + r.iloc[1:]).cumprod().reindex(sim.index[1:])
bot_g = (sim.equity / sim.equity.iloc[0]).iloc[1:]
gap = bot_g / bt_g - 1
print(f"{len(sim)} days from {sim.index[0].date()} to {sim.index[-1].date()}; trades in bot: {int(sim.n_trades.sum())}")
print(f"bot growth {bot_g.iloc[-1]-1:+.2%} vs backtest {bt_g.iloc[-1]-1:+.2%}; max |gap| {gap.abs().max():.2%}; final gap {gap.iloc[-1]:+.2%}")
