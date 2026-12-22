"""python -m trendbot run --config config.toml [--csv-folder DIR]"""
from __future__ import annotations

import argparse
import sys

import pandas as pd

from .config import ConfigError, load_config
from .data import BinanceRestSource, CsvSource
from .notify import format_report, send
from .overlay import ManualBlackout, NullOverlay
from .runner import append_log, load_state, save_state, step


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="trendbot")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="jalankan satu langkah harian (paper)")
    r.add_argument("--config", required=True)
    r.add_argument("--csv-folder", help="baca SYMBOL.csv (date,close) dari folder ini, bukan dari bursa")
    r.add_argument("--now", help="waktu UTC untuk uji, mis. 2026-12-19T00:30")
    a = p.parse_args(argv)
    try:
        cfg = load_config(a.config)
    except ConfigError as e:
        print(f"Konfigurasi ditolak: {e}", file=sys.stderr)
        return 2
    src = CsvSource(a.csv_folder) if a.csv_folder else BinanceRestSource(futures=cfg.market == "futures")
    now = pd.Timestamp(a.now) if a.now else pd.Timestamp.now("UTC").tz_localize(None)
    overlay = ManualBlackout(cfg.blackout_file) if cfg.overlay == "blackout" else NullOverlay()
    try:
        close = src.daily_closes(cfg.symbols, cfg.history_days)
        res = step(close, cfg, load_state(cfg.state_path), now, overlay)
    except Exception as e:                                # stale data, network error, ...: say so and do nothing
        send(f"Trend bot: TIDAK ada transaksi, masalah: {e}")
        return 1
    if res.ran:
        save_state(cfg.state_path, res.state)
        append_log(cfg.log_path, res)
        send(format_report(res.day, res.equity, res.drawdown, res.guard_mult, res.rows, res.trades, res.warnings, show_short=cfg.allow_short))
    elif res.warnings:
        send("Trend bot: TIDAK ada transaksi. " + "; ".join(res.warnings))
    else:
        print(f"Bar {res.day} sudah diproses; tidak ada yang dilakukan.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
