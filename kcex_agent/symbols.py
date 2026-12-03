"""Symbol and interval naming across KCEX and fallback venues.

Canonical symbol: KCEX/MEXC contract style ``BTC_USDT``.
Canonical interval: ``1m 5m 15m 30m 1h 4h 8h 1d 1w 1M``.
"""
from __future__ import annotations

import re

INTERVALS = ["1m", "2m", "3m", "5m", "15m", "30m", "1h", "4h", "8h", "1d", "1w", "1M"]
INTERVAL_SECONDS = {"1m": 60, "2m": 120, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400,
                    "8h": 28800, "1d": 86400, "1w": 604800, "1M": 2592000}
# 2m/3m are built from 1m candles (API has no Min2/Min3)
SYNTH_INTERVALS = {"2m": 2, "3m": 3}
# KCEX (MEXC contract API) interval names
KCEX_INTERVALS = {"1m": "Min1", "5m": "Min5", "15m": "Min15", "30m": "Min30", "1h": "Min60",
                  "4h": "Hour4", "8h": "Hour8", "1d": "Day1", "1w": "Week1", "1M": "Month1"}
OKX_INTERVALS = {"1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "1H", "4h": "4H",
                 "8h": "8H", "1d": "1D", "1w": "1W", "1M": "1M"}
GATE_INTERVALS = {"1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "1h", "4h": "4h",
                  "8h": "8h", "1d": "1d", "1w": "7d", "1M": "30d"}
BINANCE_INTERVALS = {k: k for k in INTERVALS}
BYBIT_INTERVALS = {"1m": "1", "5m": "5", "15m": "15", "30m": "30", "1h": "60", "4h": "240",
                   "8h": "480", "1d": "D", "1w": "W", "1M": "M"}

_ALIASES = {"min1": "1m", "min5": "5m", "min15": "15m", "min30": "30m", "min60": "1h", "60m": "1h",
            "hour1": "1h", "hour4": "4h", "hour8": "8h", "day1": "1d", "d": "1d", "1day": "1d",
            "week1": "1w", "w": "1w", "month1": "1M", "240": "4h", "60": "1h", "15": "15m", "5": "5m",
            "1": "1m", "30": "30m", "h1": "1h", "h4": "4h", "m15": "15m", "m5": "5m", "m1": "1m"}


def norm_interval(iv: str) -> str:
    s = (iv or "").strip()
    if s in INTERVALS:
        return s
    low = s.lower()
    if low in INTERVALS:
        return low
    if low in _ALIASES:
        return _ALIASES[low]
    if s == "1M" or low in ("1mo", "1mon", "month"):
        return "1M"
    raise ValueError(f"unknown interval {iv!r}; use one of {', '.join(INTERVALS)}")


def parse_intervals(spec, default: str = "15m") -> list[str]:
    """Parse '1m,3m,5m,15m' -> ['1m','5m','15m']; unsupported entries (e.g. 3m) are skipped."""
    import logging
    if isinstance(spec, (list, tuple)):
        parts = [str(x) for x in spec]
    else:
        parts = [x for x in str(spec or "").replace(";", ",").replace(" ", ",").split(",")]
    out: list[str] = []
    for x in parts:
        if not x.strip():
            continue
        try:
            iv = norm_interval(x)
        except ValueError:
            logging.getLogger("kcex.symbols").warning("interval %r not supported by KCEX, skipped (use %s)", x.strip(), ", ".join(INTERVALS))
            continue
        if iv not in out:
            out.append(iv)
    return out or [default]


_QUOTES = ("USDT", "USDC", "USD")


def norm_symbol(sym: str) -> str:
    """'btc' / 'BTCUSDT' / 'btc-usdt-swap' / 'KCEX:BTCUSDT.P' / 'BTC/USDT' -> 'BTC_USDT'."""
    s = (sym or "").strip().upper()
    if not s:
        raise ValueError("empty symbol")
    s = s.split(":")[-1]
    s = re.sub(r"\.P$", "", s)
    s = s.replace("-SWAP", "").replace("PERP", "").replace("/", "_").replace("-", "_").replace(" ", "")
    s = s.rstrip("_")
    if "_" in s:
        base, quote = s.split("_", 1)
        return f"{base}_{quote or 'USDT'}"
    for q in _QUOTES:
        if s.endswith(q) and len(s) > len(q):
            return f"{s[: -len(q)]}_{q}"
    return f"{s}_USDT"


def base_quote(sym: str) -> tuple[str, str]:
    b, q = norm_symbol(sym).split("_", 1)
    return b, q


def to_venue(sym: str, venue: str) -> str:
    b, q = base_quote(sym)
    venue = venue.lower()
    if venue in ("kcex", "mexc", "gate"):
        return f"{b}_{q}"
    if venue == "okx":
        return f"{b}-{q}-SWAP"
    if venue in ("binance", "bybit"):
        return f"{b}{q}"
    if venue in ("tradingview", "tv"):
        return f"KCEX:{b}{q}.P"
    raise ValueError(f"unknown venue {venue}")
