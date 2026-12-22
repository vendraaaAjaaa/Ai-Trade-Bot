"""Paper broker: fills at the given price, charges a fee per side, keeps signed units per symbol."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Trade:
    symbol: str
    units: float
    price: float
    fee: float

    @property
    def side(self) -> str:
        return "BELI" if self.units > 0 else "JUAL"


class PaperBroker:
    def __init__(self, equity: float, fee_per_side: float, state: dict | None = None):
        s = state or {"cash": equity, "units": {}, "fees": 0.0}
        self.cash, self.units, self.fees, self.fee_rate = s["cash"], dict(s["units"]), s["fees"], fee_per_side

    def state(self) -> dict:
        return {"cash": self.cash, "units": self.units, "fees": self.fees}

    def equity(self, prices: dict[str, float]) -> float:
        return self.cash + sum(u * prices[s] for s, u in self.units.items() if u)

    def gross(self, prices: dict[str, float]) -> float:
        eq = self.equity(prices)
        return sum(abs(u) * prices[s] for s, u in self.units.items()) / eq if eq > 0 else 0.0

    def charge_funding(self, prices: dict[str, float], annual: float, days: float = 1.0) -> float:
        cost = annual / 365 * days * sum(abs(u) * prices[s] for s, u in self.units.items())
        self.cash -= cost
        return cost

    def rebalance(self, weights: dict[str, float], prices: dict[str, float], min_trade_frac: float = 0.0,
                  only: set | None = None) -> list[Trade]:
        eq = self.equity(prices)
        trades = []
        for s in sorted(set(weights) | {k for k, u in self.units.items() if u}):
            if only is not None and s not in only:
                continue
            tgt_units = weights.get(s, 0.0) * eq / prices[s]
            d = tgt_units - self.units.get(s, 0.0)
            notional = abs(d) * prices[s]
            closing = abs(tgt_units) < 1e-12
            if notional < min_trade_frac * eq and not closing:
                continue
            if notional == 0:
                continue
            fee = notional * self.fee_rate
            self.cash -= d * prices[s] + fee
            self.fees += fee
            self.units[s] = tgt_units
            trades.append(Trade(s, d, prices[s], fee))
        self.units = {s: u for s, u in self.units.items() if abs(u) > 1e-12}
        return trades
