"""Loading and validating daily price panels, plus a point-in-time universe."""
from __future__ import annotations

import os
from typing import Protocol

import numpy as np
import pandas as pd

STABLE_OR_WRAPPED = {"usdt", "usdc", "dai", "tusd", "busd", "usde", "pyusd", "fdusd", "usdd", "gusd", "pax",
                     "xaut", "paxg", "wbtc", "weth", "steth", "wsteth", "cbbtc", "susde", "crvusd", "lend",
                     "leo", "cro", "ftt"}      # exchange tokens are kept out unless listed explicitly


def load_binance_panel(path: str) -> dict[str, pd.DataFrame]:
    """CSV with columns symbol,date,open,high,low,close. Returns {field: DataFrame(date x symbol)}."""
    d = pd.read_csv(path, usecols=["symbol", "date", "open", "high", "low", "close"])
    d["date"] = pd.to_datetime(d["date"])
    d = d.drop_duplicates(["symbol", "date"], keep="last")
    return {f: d.pivot(index="date", columns="symbol", values=f).sort_index() for f in ("open", "high", "low", "close")}


def load_coinmetrics(csv_dir: str, min_days: int = 700, exclude=STABLE_OR_WRAPPED, include=()):
    """Daily PriceUSD and market cap per coin from Coin Metrics community CSVs (close only).
    Skips stablecoins, wrapped tokens and per-chain duplicates (names containing '_')."""
    px, cap = {}, {}
    for f in sorted(os.listdir(csv_dir)):
        if not f.endswith(".csv"):
            continue
        name = f[:-4]
        if "_" in name or (name in exclude and name not in include):
            continue
        try:
            d = pd.read_csv(os.path.join(csv_dir, f), usecols=lambda c: c in ("time", "PriceUSD", "CapMrktCurUSD"))
        except ValueError:
            continue
        if "PriceUSD" not in d:
            continue
        d = d.dropna(subset=["PriceUSD"])
        if len(d) < min_days:
            continue
        d["time"] = pd.to_datetime(d["time"])
        d = d.drop_duplicates("time").set_index("time").sort_index()
        px[name] = d["PriceUSD"]
        if "CapMrktCurUSD" in d:
            cap[name] = d["CapMrktCurUSD"]
    return pd.DataFrame(px).sort_index(), pd.DataFrame(cap).sort_index()


def top_n_by_cap(cap: pd.DataFrame, price: pd.DataFrame, n: int, min_history: int = 120, lag: int = 1) -> pd.DataFrame:
    """Boolean membership: the n largest coins by market cap, using yesterday's ranking
    (lag=1) and only coins with at least `min_history` days of price."""
    cap = cap.reindex_like(price)
    hist = price.notna().cumsum()
    elig = cap.where((hist >= min_history) & price.notna())
    rank = elig.rank(axis=1, ascending=False, method="first")
    return (rank <= n).shift(lag, fill_value=False)


def validate_panel(close: pd.DataFrame, max_jump: float = 0.9) -> dict:
    """Data-quality summary: duplicates are removed on load, so check gaps, bad prices and jumps."""
    rep = dict(columns=close.shape[1], rows=close.shape[0], nonpositive=int((close <= 0).sum().sum()))
    gaps, jumps = {}, {}
    for c in close:
        s = close[c].dropna()
        if len(s) < 2:
            continue
        miss = (s.index.to_series().diff().dt.days.fillna(1) - 1).clip(lower=0).sum()
        if miss:
            gaps[c] = int(miss)
        j = (s.pct_change().abs() > max_jump).sum()
        if j:
            jumps[c] = int(j)
    rep["coins_with_gaps"], rep["coins_with_jumps"] = gaps, jumps
    return rep


class DataSource(Protocol):
    def daily_closes(self, symbols: list[str], days: int) -> pd.DataFrame: ...


class CsvSource:
    """Reads one CSV per symbol with columns date,close (used for tests and offline paper runs)."""

    def __init__(self, folder: str):
        self.folder = folder

    def daily_closes(self, symbols, days):
        cols = {}
        for s in symbols:
            d = pd.read_csv(os.path.join(self.folder, f"{s}.csv"), parse_dates=["date"]).set_index("date")["close"]
            cols[s] = d.sort_index().tail(days)
        return pd.DataFrame(cols).sort_index()


def parse_klines(rows: list, now_ms: int | None = None) -> pd.Series:
    """Binance kline rows [openTime, o, h, l, c, v, closeTime, ...] -> close Series indexed by UTC open date.
    Bars that have not closed yet are dropped."""
    out = {}
    for r in rows:
        if now_ms is not None and int(r[6]) >= now_ms:
            continue
        out[pd.Timestamp(int(r[0]), unit="ms").normalize()] = float(r[4])
    return pd.Series(out, dtype=float).sort_index()


class BinanceRestSource:
    """Public daily klines over REST. Spot: api.binance.com /api/v3/klines; perpetuals: fapi.binance.com /fapi/v1/klines.
    NOT tested against the live server from the development sandbox (network blocked there);
    only `parse_klines` is unit tested. Check it with a short paper run before relying on it."""

    def __init__(self, futures: bool = False, timeout: float = 20.0):
        self.base = "https://fapi.binance.com/fapi/v1/klines" if futures else "https://api.binance.com/api/v3/klines"
        self.limit, self.timeout = (1500 if futures else 1000), timeout

    def _get(self, symbol: str, end_ms: int | None) -> list:
        import json, urllib.parse, urllib.request
        q = {"symbol": symbol, "interval": "1d", "limit": self.limit}
        if end_ms is not None:
            q["endTime"] = end_ms
        with urllib.request.urlopen(f"{self.base}?{urllib.parse.urlencode(q)}", timeout=self.timeout) as r:
            return json.load(r)

    def daily_closes(self, symbols, days):
        import time
        now_ms = int(time.time() * 1000)
        cols = {}
        for s in symbols:
            rows, end = [], None
            while len(rows) < days:
                chunk = self._get(s, end)
                if not chunk:
                    break
                rows = chunk + rows
                end = int(chunk[0][0]) - 1
                if len(chunk) < self.limit:
                    break
            cols[s] = parse_klines(rows, now_ms).tail(days)
        return pd.DataFrame(cols).sort_index()
