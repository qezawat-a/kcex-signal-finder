"""Normalized market data models shared by every source."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any


@dataclass
class Ticker:
    symbol: str                 # canonical BTC_USDT
    last: float
    change_pct: float           # 24h % change (e.g. -0.65)
    high24: float = 0.0
    low24: float = 0.0
    volume_usdt: float = 0.0    # 24h quote turnover (USDT)
    volume_contracts: float = 0.0
    bid: float = 0.0
    ask: float = 0.0
    funding_rate: float | None = None   # per period, fraction (0.0001 = 0.01%)
    open_interest: float | None = None  # in contracts (KCEX holdVol)
    open_interest_usdt: float | None = None
    index_price: float | None = None
    mark_price: float | None = None     # KCEX fairPrice
    ts: int = 0                 # ms
    source: str = "kcex"
    open24: float | None = None  # price 24h ago (rolling), when known - lets WS ticks keep a true 24h %

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Kline:
    t: int          # open time, seconds
    o: float
    h: float
    l: float
    c: float
    v: float        # volume (contracts or base)
    q: float = 0.0  # quote turnover (USDT)


@dataclass
class Depth:
    symbol: str
    bids: list[tuple[float, float]]   # (price, size)
    asks: list[tuple[float, float]]
    ts: int = 0
    source: str = "kcex"

    def imbalance(self, levels: int = 20) -> float:
        """(bid_vol - ask_vol) / (bid_vol + ask_vol) over N levels, -1..1."""
        b = sum(s for _, s in self.bids[:levels])
        a = sum(s for _, s in self.asks[:levels])
        return 0.0 if a + b == 0 else (b - a) / (a + b)

    def spread_pct(self) -> float:
        if not self.bids or not self.asks:
            return 0.0
        mid = (self.bids[0][0] + self.asks[0][0]) / 2
        return (self.asks[0][0] - self.bids[0][0]) / mid * 100 if mid else 0.0


@dataclass
class Trade:
    symbol: str
    price: float
    qty: float          # contracts (KCEX) - multiply by contract_size for coins
    side: str           # BUY / SELL (taker side)
    ts: int             # ms
    notional_usdt: float = 0.0
    source: str = "kcex"


@dataclass
class ContractInfo:
    symbol: str
    base: str
    quote: str
    contract_size: float = 1.0
    max_leverage: int = 0
    price_unit: float = 0.0
    taker_fee: float = 0.0
    maker_fee: float = 0.0
    is_new: bool = False
    is_hot: bool = False
    hidden: bool = False
    state: int = 0          # 0 = trading
    created_ms: int = 0
    concepts: list[str] = field(default_factory=list)
    source: str = "kcex"


@dataclass
class Funding:
    symbol: str
    rate: float
    next_settle_ms: int = 0
    cycle_hours: int = 8
    max_rate: float | None = None
    min_rate: float | None = None
    source: str = "kcex"
