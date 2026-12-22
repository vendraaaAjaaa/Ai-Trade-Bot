"""Bot configuration (TOML). The bot refuses anything but paper mode."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field

from .risk import GuardConfig
from .sizing import SizingConfig


class ConfigError(ValueError):
    pass


@dataclass
class BotConfig:
    symbols: list[str]
    mode: str = "paper"
    market: str = "spot"                 # spot | futures
    allow_short: bool = False
    target_vol: float = 0.25
    max_gross: float = 1.0
    max_coin: float = 0.5
    rebalance_threshold: float = 0.20
    fee_per_side: float = 0.001          # fee + slippage assumed for paper fills
    funding_annual: float = 0.0          # paper funding drag on gross exposure (futures)
    start_equity: float = 10_000.0
    min_trade_frac: float = 0.0          # ignore trades smaller than this share of equity (0 = off, matches the backtest)
    min_history_days: int = 120
    history_days: int = 1000
    max_data_age_days: float = 1.5
    guard: GuardConfig = field(default_factory=GuardConfig)
    overlay: str = "none"                # none | blackout
    blackout_file: str = ""
    state_path: str = "state/state.json"
    log_path: str = "state/log.csv"

    def validate(self) -> "BotConfig":
        if self.mode != "paper":
            raise ConfigError("hanya mode 'paper' yang diizinkan; order sungguhan belum diimplementasikan")
        if self.market not in ("spot", "futures"):
            raise ConfigError("market harus 'spot' atau 'futures'")
        if not self.symbols or len(set(self.symbols)) != len(self.symbols):
            raise ConfigError("symbols kosong atau ada duplikat")
        if self.market == "spot" and (self.allow_short or self.max_gross > 1.0):
            raise ConfigError("spot tidak boleh short atau leverage (max_gross harus <= 1)")
        if not 0 < self.target_vol <= 1.0:
            raise ConfigError("target_vol harus di antara 0 dan 1")
        if not 0 < self.max_gross <= 3.0:
            raise ConfigError("max_gross harus di antara 0 dan 3")
        if not 0 < self.max_coin <= self.max_gross:
            raise ConfigError("max_coin harus > 0 dan <= max_gross")
        if self.history_days < 400:
            raise ConfigError("history_days minimal 400 supaya lookback 360 hari terisi")
        if self.overlay not in ("none", "blackout"):
            raise ConfigError("overlay harus 'none' atau 'blackout'")
        return self

    def sizing(self) -> SizingConfig:
        return SizingConfig(target_vol=self.target_vol, long_only=not self.allow_short, max_gross=self.max_gross,
                            max_coin=self.max_coin, rebalance_threshold=self.rebalance_threshold)


def load_config(path: str) -> BotConfig:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    g = raw.pop("guard", {})
    try:
        cfg = BotConfig(guard=GuardConfig(**g), **raw)
    except TypeError as e:
        raise ConfigError(f"konfigurasi tidak dikenal: {e}") from e
    return cfg.validate()
