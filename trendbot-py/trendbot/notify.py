"""Telegram notification and the plain-text daily report."""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request


def format_report(day, equity, drawdown, guard_mult, rows, trades, warnings, mode="paper", show_short=False) -> str:
    """rows: list of dicts(symbol, long, short, weight, held). Short Indonesian text."""
    head = f"Trend bot ({mode}) {day}\nEkuitas {equity:,.2f} | drawdown dari puncak {drawdown:.1%}"
    if guard_mult < 1:
        head += f"\nPENGAMAN AKTIF: ukuran posisi x{guard_mult:g}"
    lines = [head, ""]
    for r in rows:
        sig = f"sinyal naik {r['long']:.2f}" + (f", turun {r['short']:.2f}" if show_short else "")
        lines.append(f"{r['symbol']}: {sig}, target {r['weight']:+.1%}, ditahan {r['held']:+.1%}")
    lines.append("")
    if trades:
        lines.append("Transaksi paper:")
        lines += [f"- {t.side} {t.symbol} {abs(t.units):.6g} @ {t.price:,.4f} (fee {t.fee:.2f})" for t in trades]
    else:
        lines.append("Tidak ada transaksi hari ini.")
    for w in warnings:
        lines.append(f"PERINGATAN: {w}")
    lines.append("Paper trading: tidak ada order sungguhan.")
    return "\n".join(lines)


def send(text: str, log=print) -> bool:
    """Send via Telegram if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are set; otherwise print."""
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        log(text)
        return False
    data = urllib.parse.urlencode({"chat_id": chat, "text": text[:4000]}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return bool(json.load(r).get("ok"))
    except Exception as e:                       # never let a notification failure stop the bot
        log(f"gagal kirim Telegram: {e}")
        log(text)
        return False
