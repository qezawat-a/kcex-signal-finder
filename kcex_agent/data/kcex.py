"""KCEX public futures REST source (unofficial, MEXC-contract compatible).

Base: https://www.kcex.com/fapi/v1/contract  (verified 2026-12-03, see DATA_SOURCES.md)
MEXC uses the identical schema at https://contract.mexc.com/api/v1/contract, so
``MexcSource`` is the same parser with another base URL (first fallback).
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from ..net import Http, RateLimited, SourceError
from ..symbols import KCEX_INTERVALS, INTERVAL_SECONDS, norm_interval, norm_symbol
from .models import ContractInfo, Depth, Funding, Kline, Ticker, Trade


def _ok(payload: Any, name: str) -> Any:
    if not isinstance(payload, dict):
        raise SourceError(f"{name}: unexpected payload type {type(payload).__name__}")
    if payload.get("code") in (510, "510"):
        raise RateLimited(f"{name}: rate limited (code 510)")
    if payload.get("success") is False or payload.get("code") not in (0, None, "0"):
        raise SourceError(f"{name}: API error code={payload.get('code')} msg={payload.get('message') or payload.get('msg')}")
    return payload.get("data")


# ---------------- parsers (pure, unit-tested with recorded fixtures) ----------------

def rolling_change_rate(d: dict) -> float | None:
    """Rolling-24h change as a fraction, or None when the payload does not carry it.

    KCEX/MEXC ``riseFallRate`` is NOT a 24h change: it is the change since the UTC+8 day
    open (``riseFallRates.zone == "UTC+8"``), i.e. since 00:00 Beijing / 19:30 Tehran.
    ``riseFallRatesOfTimezone`` is ``[rolling 24h, UTC+0 day, UTC+8 day]``; element 0 is
    what the KCEX app shows as the 24h %. (Verified 2026-12-03 against 1m klines:
    MEME_USDT riseFallRate +7% vs rolling +106%, the app showed +108.5%.)
    """
    tz = d.get("riseFallRatesOfTimezone")
    if isinstance(tz, (list, tuple)) and tz and tz[0] is not None:
        try:
            return float(tz[0])
        except (TypeError, ValueError):
            return None
    return None


def parse_ticker(d: dict, source: str = "kcex", contract_size: float | None = None) -> Ticker:
    last = float(d.get("lastPrice") or 0)
    rate = rolling = rolling_change_rate(d)
    if rate is None:
        rate = float(d.get("riseFallRate") or 0)
    oi = d.get("holdVol")
    oi_usdt = None
    if oi is not None and contract_size:
        oi_usdt = float(oi) * contract_size * last
    return Ticker(
        symbol=d["symbol"], last=last,
        change_pct=round(rate * 100, 4),
        high24=float(d.get("high24Price") or 0), low24=float(d.get("lower24Price") or 0),
        volume_usdt=float(d.get("amount24") or 0), volume_contracts=float(d.get("volume24") or 0),
        bid=float(d.get("bid1") or 0), ask=float(d.get("ask1") or 0),
        funding_rate=None if d.get("fundingRate") is None else float(d["fundingRate"]),
        open_interest=None if oi is None else float(oi), open_interest_usdt=oi_usdt,
        index_price=None if d.get("indexPrice") is None else float(d["indexPrice"]),
        mark_price=None if d.get("fairPrice") is None else float(d["fairPrice"]),
        ts=int(d.get("timestamp") or time.time() * 1000), source=source,
        open24=(last / (1 + rate)) if (rolling is not None and last and rate > -1) else None)


def parse_tickers(payload: Any, source: str = "kcex", sizes: dict[str, float] | None = None,
                  quote: str | None = "USDT") -> list[Ticker]:
    data = _ok(payload, source)
    if isinstance(data, dict):
        data = [data]
    out = []
    for d in data or []:
        sym = d.get("symbol", "")
        if quote and not sym.endswith("_" + quote):
            continue
        out.append(parse_ticker(d, source, (sizes or {}).get(sym)))
    return out


def parse_klines(payload: Any, source: str = "kcex") -> list[Kline]:
    d = _ok(payload, source) or {}
    ts = d.get("time") or []
    out = []
    for i, t in enumerate(ts):
        out.append(Kline(t=int(t), o=float(d["open"][i]), h=float(d["high"][i]), l=float(d["low"][i]),
                         c=float(d["close"][i]), v=float((d.get("vol") or [0] * len(ts))[i]),
                         q=float((d.get("amount") or [0] * len(ts))[i])))
    return out


def parse_depth(payload: Any, symbol: str, source: str = "kcex") -> Depth:
    d = _ok(payload, source) or {}
    bids = [(float(x[0]), float(x[1])) for x in d.get("bids", [])]
    asks = [(float(x[0]), float(x[1])) for x in d.get("asks", [])]
    return Depth(symbol=symbol, bids=bids, asks=asks, ts=int(d.get("timestamp") or 0), source=source)


def parse_deals(payload: Any, symbol: str, contract_size: float = 1.0, source: str = "kcex") -> list[Trade]:
    data = payload if isinstance(payload, list) else _ok(payload, source)
    return [deal_to_trade(x, symbol, contract_size) for x in data or []]


def deal_to_trade(x: dict, symbol: str, contract_size: float = 1.0) -> Trade:
    """KCEX deal: p=price v=vol(contracts) T=1 buy/2 sell (taker) O=open/close flag M=maker flag t=ms."""
    p, v = float(x["p"]), float(x["v"])
    side = "BUY" if int(x.get("T", 1)) == 1 else "SELL"
    return Trade(symbol=symbol, price=p, qty=v, side=side, ts=int(x.get("t", 0)),
                 notional_usdt=p * v * contract_size)


def parse_funding(payload: Any, source: str = "kcex") -> Funding:
    d = _ok(payload, source) or {}
    return Funding(symbol=d.get("symbol", ""), rate=float(d.get("fundingRate") or 0),
                   next_settle_ms=int(d.get("nextSettleTime") or 0), cycle_hours=int(d.get("collectCycle") or 8),
                   max_rate=d.get("maxFundingRate"), min_rate=d.get("minFundingRate"), source=source)


def parse_contracts_v2(payload: Any, source: str = "kcex") -> list[ContractInfo]:
    """/contract/detailV2?client=web - abbreviated keys (see PARAMETERS.md)."""
    out = []
    for d in _ok(payload, source) or []:
        out.append(ContractInfo(
            symbol=d["symbol"], base=d.get("bc", ""), quote=d.get("qc", ""),
            contract_size=float(d.get("cs") or 1), max_leverage=int(d.get("maxL") or 0),
            price_unit=float(d.get("pu") or 0), taker_fee=float(d.get("tfr") or 0), maker_fee=float(d.get("mfr") or 0),
            is_new=bool(d.get("in")), is_hot=bool(d.get("ih")), hidden=bool(d.get("ihd")),
            state=int(d.get("state") or 0), created_ms=int(d.get("ct") or 0), concepts=list(d.get("cp") or []),
            source=source))
    return out


def parse_contracts_v1(payload: Any, source: str = "kcex") -> list[ContractInfo]:
    """/contract/detail - full key names (MEXC style)."""
    data = _ok(payload, source) or []
    if isinstance(data, dict):
        data = [data]
    out = []
    for d in data:
        out.append(ContractInfo(
            symbol=d["symbol"], base=d.get("baseCoin", ""), quote=d.get("quoteCoin", ""),
            contract_size=float(d.get("contractSize") or 1), max_leverage=int(d.get("maxLeverage") or 0),
            price_unit=float(d.get("priceUnit") or 0), taker_fee=float(d.get("takerFeeRate") or 0),
            maker_fee=float(d.get("makerFeeRate") or 0), is_new=bool(d.get("isNew")), is_hot=bool(d.get("isHot")),
            hidden=bool(d.get("isHidden")), state=int(d.get("state") or 0), created_ms=int(d.get("createTime") or 0),
            concepts=list(d.get("conceptPlate") or []), source=source))
    return out


# ---------------- source ----------------

class KcexSource:
    name = "kcex"
    is_fallback = False
    DEFAULT_BASE = "https://www.kcex.com/fapi/v1/contract"
    KLINE_LIMIT = 2000  # server returns at most ~2000 candles per call

    def __init__(self, base: str | None = None, proxy: str = "", timeout: float = 12.0):
        self.base = (base or self.DEFAULT_BASE).rstrip("/")
        self.http = Http(proxy=proxy, timeout=timeout, name=self.name)
        self._sizes: dict[str, float] = {}
        self._contracts: list[ContractInfo] = []
        self._contracts_ts = 0.0
        self._lock = asyncio.Lock()
        self._next_slot = 0.0
        # KCEX/MEXC public limit is ~20 requests / 2 s per IP -> stay at ~7 req/s
        self.min_interval = 0.15

    async def _throttle(self) -> None:
        async with self._lock:
            now = time.monotonic()
            wait = self._next_slot - now
            self._next_slot = max(now, self._next_slot) + self.min_interval
        if wait > 0:
            await asyncio.sleep(wait)

    async def _get(self, path: str, params: dict | None = None) -> Any:
        url = f"{self.base}/{path.lstrip('/')}"
        for attempt in range(4):
            await self._throttle()
            payload = await self.http.get_json(url, params)
            if isinstance(payload, dict) and payload.get("code") in (510, "510") and attempt < 3:
                await asyncio.sleep(1.0 + attempt)
                continue
            return payload
        return payload

    async def ping(self) -> int:
        return int(_ok(await self._get("ping"), self.name))

    async def contracts(self, force: bool = False) -> list[ContractInfo]:
        if self._contracts and not force and time.time() - self._contracts_ts < 3600:
            return self._contracts
        try:
            cs = parse_contracts_v2(await self._get("detailV2", {"client": "web"}), self.name)
        except SourceError:
            cs = parse_contracts_v1(await self._get("detail"), self.name)
        self._contracts = cs
        self._contracts_ts = time.time()
        self._sizes = {c.symbol: c.contract_size for c in cs}
        return cs

    async def contract_size(self, symbol: str) -> float:
        if symbol not in self._sizes:
            try:
                await self.contracts()
            except SourceError:
                return 1.0
        return self._sizes.get(symbol, 1.0)

    async def tickers(self) -> list[Ticker]:
        if not self._sizes:
            try:
                await self.contracts()
            except SourceError:
                pass
        return parse_tickers(await self._get("ticker"), self.name, self._sizes)

    async def ticker(self, symbol: str) -> Ticker:
        symbol = norm_symbol(symbol)
        size = await self.contract_size(symbol)
        data = _ok(await self._get("ticker", {"symbol": symbol}), self.name)
        if not data:
            raise SourceError(f"{self.name}: unknown symbol {symbol}")
        return parse_ticker(data if isinstance(data, dict) else data[0], self.name, size)

    async def klines(self, symbol: str, interval: str = "15m", limit: int = 300,
                     start: int | None = None, end: int | None = None, price_type: str = "last") -> list[Kline]:
        symbol, iv = norm_symbol(symbol), norm_interval(interval)
        end = end or int(time.time())
        start = start or end - INTERVAL_SECONDS[iv] * min(limit, self.KLINE_LIMIT)
        path = {"last": f"kline/{symbol}", "index": f"kline/index_price/{symbol}",
                "mark": f"kline/fair_price/{symbol}"}[price_type]
        out: list[Kline] = []
        cur = start
        # paginate forward for long backtests
        while cur < end:
            chunk_end = min(end, cur + INTERVAL_SECONDS[iv] * self.KLINE_LIMIT)
            ks = parse_klines(await self._get(path, {"interval": KCEX_INTERVALS[iv], "start": cur, "end": chunk_end}), self.name)
            if not ks:
                cur = chunk_end
                continue
            out.extend(k for k in ks if not out or k.t > out[-1].t)
            if chunk_end >= end:
                break
            cur = ks[-1].t + INTERVAL_SECONDS[iv]
        return out[-limit:] if limit else out

    async def depth(self, symbol: str, limit: int = 50) -> Depth:
        symbol = norm_symbol(symbol)
        return parse_depth(await self._get(f"depth/{symbol}", {"limit": limit}), symbol, self.name)

    async def trades(self, symbol: str, limit: int = 100) -> list[Trade]:
        symbol = norm_symbol(symbol)
        size = await self.contract_size(symbol)
        return parse_deals(await self._get(f"deals/{symbol}", {"limit": limit}), symbol, size, self.name)

    async def funding(self, symbol: str) -> Funding:
        return parse_funding(await self._get(f"funding_rate/{norm_symbol(symbol)}"), self.name)

    async def funding_history(self, symbol: str, page_size: int = 20) -> list[dict]:
        d = _ok(await self._get("funding_rate/history", {"symbol": norm_symbol(symbol), "page_num": 1,
                                                         "page_size": page_size}), self.name) or {}
        return d.get("resultList", [])

    async def index_price(self, symbol: str) -> float:
        return float((_ok(await self._get(f"index_price/{norm_symbol(symbol)}"), self.name) or {}).get("indexPrice"))

    async def mark_price(self, symbol: str) -> float:
        return float((_ok(await self._get(f"fair_price/{norm_symbol(symbol)}"), self.name) or {}).get("fairPrice"))


class MexcSource(KcexSource):
    """MEXC USDT-M perpetual - identical API schema to KCEX (KCEX is a MEXC-stack exchange)."""
    name = "mexc"
    is_fallback = True
    DEFAULT_BASE = "https://contract.mexc.com/api/v1/contract"

    async def contracts(self, force: bool = False) -> list[ContractInfo]:
        if self._contracts and not force and time.time() - self._contracts_ts < 3600:
            return self._contracts
        cs = parse_contracts_v1(await self._get("detail"), self.name)
        self._contracts, self._contracts_ts = cs, time.time()
        self._sizes = {c.symbol: c.contract_size for c in cs}
        return cs
