"""Fallback public futures sources (USDT-M perpetuals only), used when KCEX is
blocked/unavailable. Every object they return carries ``source=<venue>`` so alerts
can be labelled "FALLBACK: <venue>".

Reachability from a US cloud IP (tested 2026-12-03): MEXC, Gate, OKX OK;
Binance (451) and Bybit (403) geo-blocked. From other regions it differs - the
manager simply tries them in the configured order.
"""
from __future__ import annotations

import time
from typing import Any

from ..net import Http, SourceError
from ..symbols import (BINANCE_INTERVALS, BYBIT_INTERVALS, GATE_INTERVALS, INTERVAL_SECONDS, OKX_INTERVALS,
                       norm_interval, norm_symbol, to_venue)
from .models import ContractInfo, Depth, Funding, Kline, Ticker, Trade


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


class _Base:
    name = "base"
    is_fallback = True
    BASE = ""

    def __init__(self, proxy: str = "", timeout: float = 12.0, base: str | None = None):
        self.base = (base or self.BASE).rstrip("/")
        self.http = Http(proxy=proxy, timeout=timeout, name=self.name)
        self._sizes: dict[str, float] = {}

    async def _get(self, path: str, params: dict | None = None) -> Any:
        return await self.http.get_json(f"{self.base}{path}", params)

    async def ticker(self, symbol: str) -> Ticker:
        symbol = norm_symbol(symbol)
        for t in await self.tickers():
            if t.symbol == symbol:
                return t
        raise SourceError(f"{self.name}: unknown symbol {symbol}")

    async def contract_size(self, symbol: str) -> float:
        if not self._sizes:
            try:
                await self.contracts()
            except SourceError:
                pass
        return self._sizes.get(norm_symbol(symbol), 1.0)

    async def ping(self) -> int:
        await self.tickers()
        return int(time.time() * 1000)

    async def index_price(self, symbol: str) -> float:
        t = await self.ticker(symbol)
        return t.index_price or t.last

    async def mark_price(self, symbol: str) -> float:
        t = await self.ticker(symbol)
        return t.mark_price or t.last

    async def funding_history(self, symbol: str, page_size: int = 20) -> list[dict]:
        return []


# ----------------------------------------------------------------- Gate.io
class GateSource(_Base):
    name = "gate"
    BASE = "https://api.gateio.ws/api/v4/futures/usdt"

    async def contracts(self, force: bool = False) -> list[ContractInfo]:
        data = await self._get("/contracts")
        out = []
        for d in data:
            sym = d["name"]
            out.append(ContractInfo(symbol=sym, base=sym.split("_")[0], quote="USDT",
                                    contract_size=_f(d.get("quanto_multiplier"), 1), max_leverage=int(_f(d.get("leverage_max"))),
                                    price_unit=_f(d.get("order_price_round")), taker_fee=_f(d.get("taker_fee_rate")),
                                    maker_fee=_f(d.get("maker_fee_rate")), hidden=bool(d.get("in_delisting")),
                                    created_ms=int(_f(d.get("create_time")) * 1000), source=self.name))
        self._sizes = {c.symbol: c.contract_size for c in out}
        return out

    async def tickers(self) -> list[Ticker]:
        data = await self._get("/tickers")
        if not self._sizes:
            try:
                await self.contracts()
            except SourceError:
                pass
        out = []
        for d in data:
            sym = d.get("contract", "")
            if not sym.endswith("_USDT"):
                continue
            last = _f(d.get("last"))
            oi = _f(d.get("total_size"), 0) or None
            cs = self._sizes.get(sym, 1.0)
            out.append(Ticker(symbol=sym, last=last, change_pct=_f(d.get("change_percentage")),
                              high24=_f(d.get("high_24h")), low24=_f(d.get("low_24h")),
                              volume_usdt=_f(d.get("volume_24h_quote") or d.get("volume_24h_settle")),
                              volume_contracts=_f(d.get("volume_24h")), bid=_f(d.get("highest_bid")),
                              ask=_f(d.get("lowest_ask")), funding_rate=_f(d.get("funding_rate"), 0),
                              open_interest=oi, open_interest_usdt=(oi * cs * last) if oi else None,
                              index_price=_f(d.get("index_price")) or None, mark_price=_f(d.get("mark_price")) or None,
                              ts=int(time.time() * 1000), source=self.name))
        return out

    async def klines(self, symbol: str, interval: str = "15m", limit: int = 300,
                     start: int | None = None, end: int | None = None, price_type: str = "last") -> list[Kline]:
        sym, iv = to_venue(symbol, "gate"), norm_interval(interval)
        end = end or int(time.time())
        start = start or end - INTERVAL_SECONDS[iv] * limit
        out: list[Kline] = []
        cur = start
        while cur < end:
            ce = min(end, cur + INTERVAL_SECONDS[iv] * 1999)
            data = await self._get("/candlesticks", {"contract": ("mark_" if price_type == "mark" else "index_" if price_type == "index" else "") + sym,
                                                     "interval": GATE_INTERVALS[iv], "from": cur, "to": ce})
            ks = [Kline(t=int(d["t"]), o=_f(d["o"]), h=_f(d["h"]), l=_f(d["l"]), c=_f(d["c"]), v=_f(d.get("v")),
                        q=_f(d.get("sum"))) for d in data]
            out.extend(k for k in ks if not out or k.t > out[-1].t)
            cur = ce + 1
        return out[-limit:]

    async def depth(self, symbol: str, limit: int = 50) -> Depth:
        d = await self._get("/order_book", {"contract": to_venue(symbol, "gate"), "limit": min(limit, 100)})
        return Depth(symbol=norm_symbol(symbol), bids=[(_f(x["p"]), _f(x["s"])) for x in d.get("bids", [])],
                     asks=[(_f(x["p"]), _f(x["s"])) for x in d.get("asks", [])],
                     ts=int(_f(d.get("current")) * 1000), source=self.name)

    async def trades(self, symbol: str, limit: int = 100) -> list[Trade]:
        sym = norm_symbol(symbol)
        cs = await self.contract_size(sym)
        data = await self._get("/trades", {"contract": sym, "limit": limit})
        out = []
        for d in data:
            size = _f(d.get("size"))
            p = _f(d.get("price"))
            out.append(Trade(symbol=sym, price=p, qty=abs(size), side="BUY" if size > 0 else "SELL",
                             ts=int(_f(d.get("create_time_ms") or _f(d.get("create_time")) * 1000)),
                             notional_usdt=abs(size) * cs * p))
        return out

    async def funding(self, symbol: str) -> Funding:
        d = await self._get(f"/contracts/{to_venue(symbol, 'gate')}")
        return Funding(symbol=norm_symbol(symbol), rate=_f(d.get("funding_rate")),
                       next_settle_ms=int(_f(d.get("funding_next_apply")) * 1000),
                       cycle_hours=int(_f(d.get("funding_interval"), 28800) / 3600), source=self.name)


# ----------------------------------------------------------------- OKX
class OkxSource(_Base):
    name = "okx"
    BASE = "https://www.okx.com/api/v5"

    @staticmethod
    def _data(p: Any) -> Any:
        if not isinstance(p, dict) or str(p.get("code")) != "0":
            raise SourceError(f"okx: API error {str(p)[:200]}")
        return p.get("data")

    async def contracts(self, force: bool = False) -> list[ContractInfo]:
        out = []
        for d in self._data(await self._get("/public/instruments", {"instType": "SWAP"})):
            if d.get("settleCcy") != "USDT":
                continue
            sym = norm_symbol(d["instId"])
            out.append(ContractInfo(symbol=sym, base=sym.split("_")[0], quote="USDT", contract_size=_f(d.get("ctVal"), 1),
                                    max_leverage=int(_f(d.get("lever"))), price_unit=_f(d.get("tickSz")),
                                    created_ms=int(_f(d.get("listTime"))), state=0 if d.get("state") == "live" else 1,
                                    source=self.name))
        self._sizes = {c.symbol: c.contract_size for c in out}
        return out

    async def tickers(self) -> list[Ticker]:
        data = self._data(await self._get("/market/tickers", {"instType": "SWAP"}))
        oi_map: dict[str, tuple[float, float]] = {}
        try:
            for d in self._data(await self._get("/public/open-interest", {"instType": "SWAP"})):
                oi_map[d["instId"]] = (_f(d.get("oi")), _f(d.get("oiCcy")))
        except SourceError:
            pass
        out = []
        for d in data:
            if not d["instId"].endswith("-USDT-SWAP"):
                continue
            last, open24 = _f(d.get("last")), _f(d.get("open24h"))
            oi, oiccy = oi_map.get(d["instId"], (None, None))
            out.append(Ticker(symbol=norm_symbol(d["instId"]), last=last,
                              change_pct=round((last - open24) / open24 * 100, 4) if open24 else 0.0,
                              high24=_f(d.get("high24h")), low24=_f(d.get("low24h")),
                              volume_usdt=_f(d.get("volCcy24h")) * last, volume_contracts=_f(d.get("vol24h")),
                              bid=_f(d.get("bidPx")), ask=_f(d.get("askPx")), open_interest=oi,
                              open_interest_usdt=(oiccy * last) if oiccy else None, ts=int(_f(d.get("ts"))),
                              source=self.name))
        return out

    async def ticker(self, symbol: str) -> Ticker:
        d = self._data(await self._get("/market/ticker", {"instId": to_venue(symbol, "okx")}))
        if not d:
            raise SourceError(f"okx: unknown symbol {symbol}")
        d = d[0]
        last, open24 = _f(d.get("last")), _f(d.get("open24h"))
        return Ticker(symbol=norm_symbol(symbol), last=last,
                      change_pct=round((last - open24) / open24 * 100, 4) if open24 else 0.0,
                      high24=_f(d.get("high24h")), low24=_f(d.get("low24h")), volume_usdt=_f(d.get("volCcy24h")) * last,
                      bid=_f(d.get("bidPx")), ask=_f(d.get("askPx")), ts=int(_f(d.get("ts"))), source=self.name)

    async def klines(self, symbol: str, interval: str = "15m", limit: int = 300,
                     start: int | None = None, end: int | None = None, price_type: str = "last") -> list[Kline]:
        inst, iv = to_venue(symbol, "okx"), norm_interval(interval)
        path = {"last": "/market/history-candles", "mark": "/market/history-mark-price-candles",
                "index": "/market/history-index-candles"}[price_type]
        if price_type == "index":
            inst = inst.replace("-SWAP", "")
        end_ms = (end or int(time.time())) * 1000
        start_s = start or (end_ms // 1000 - INTERVAL_SECONDS[iv] * limit)
        out: list[Kline] = []
        after = end_ms + 1
        for _ in range(200):
            rows = self._data(await self._get(path, {"instId": inst, "bar": OKX_INTERVALS[iv], "after": after, "limit": 100}))
            if not rows:
                break
            for r in rows:
                out.append(Kline(t=int(r[0]) // 1000, o=_f(r[1]), h=_f(r[2]), l=_f(r[3]), c=_f(r[4]), v=_f(r[5]),
                                 q=_f(r[7]) if len(r) > 7 else 0.0))
            after = int(rows[-1][0])
            if after // 1000 <= start_s:
                break
        out = sorted({k.t: k for k in out if k.t >= start_s}.values(), key=lambda k: k.t)
        return out[-limit:]

    async def depth(self, symbol: str, limit: int = 50) -> Depth:
        d = self._data(await self._get("/market/books", {"instId": to_venue(symbol, "okx"), "sz": min(limit, 400)}))[0]
        return Depth(symbol=norm_symbol(symbol), bids=[(_f(x[0]), _f(x[1])) for x in d["bids"]],
                     asks=[(_f(x[0]), _f(x[1])) for x in d["asks"]], ts=int(_f(d.get("ts"))), source=self.name)

    async def trades(self, symbol: str, limit: int = 100) -> list[Trade]:
        sym = norm_symbol(symbol)
        cs = await self.contract_size(sym)
        rows = self._data(await self._get("/market/trades", {"instId": to_venue(sym, "okx"), "limit": min(limit, 500)}))
        return [Trade(symbol=sym, price=_f(r["px"]), qty=_f(r["sz"]), side=r["side"].upper(), ts=int(_f(r["ts"])),
                      notional_usdt=_f(r["px"]) * _f(r["sz"]) * cs) for r in rows]

    async def funding(self, symbol: str) -> Funding:
        d = self._data(await self._get("/public/funding-rate", {"instId": to_venue(symbol, "okx")}))[0]
        return Funding(symbol=norm_symbol(symbol), rate=_f(d.get("fundingRate")),
                       next_settle_ms=int(_f(d.get("nextFundingTime") or d.get("fundingTime"))), source=self.name)


# ----------------------------------------------------------------- Binance USDT-M
class BinanceSource(_Base):
    name = "binance"
    BASE = "https://fapi.binance.com"

    async def contracts(self, force: bool = False) -> list[ContractInfo]:
        d = await self._get("/fapi/v1/exchangeInfo")
        out = []
        for s in d.get("symbols", []):
            if s.get("contractType") != "PERPETUAL" or s.get("quoteAsset") != "USDT":
                continue
            out.append(ContractInfo(symbol=norm_symbol(s["symbol"]), base=s["baseAsset"], quote="USDT",
                                    created_ms=int(s.get("onboardDate") or 0),
                                    state=0 if s.get("status") == "TRADING" else 1, source=self.name))
        self._sizes = {c.symbol: 1.0 for c in out}
        return out

    async def tickers(self) -> list[Ticker]:
        rows = await self._get("/fapi/v1/ticker/24hr")
        prem = {p["symbol"]: p for p in await self._get("/fapi/v1/premiumIndex")}
        out = []
        for r in rows:
            if not r["symbol"].endswith("USDT"):
                continue
            p = prem.get(r["symbol"], {})
            out.append(Ticker(symbol=norm_symbol(r["symbol"]), last=_f(r["lastPrice"]),
                              change_pct=_f(r["priceChangePercent"]), high24=_f(r["highPrice"]), low24=_f(r["lowPrice"]),
                              volume_usdt=_f(r["quoteVolume"]), volume_contracts=_f(r["volume"]),
                              funding_rate=_f(p.get("lastFundingRate"), 0) if p else None,
                              index_price=_f(p.get("indexPrice")) or None, mark_price=_f(p.get("markPrice")) or None,
                              ts=int(r.get("closeTime") or 0), source=self.name))
        return out

    async def klines(self, symbol: str, interval: str = "15m", limit: int = 300,
                     start: int | None = None, end: int | None = None, price_type: str = "last") -> list[Kline]:
        sym, iv = to_venue(symbol, "binance"), norm_interval(interval)
        path = {"last": "/fapi/v1/klines", "mark": "/fapi/v1/markPriceKlines", "index": "/fapi/v1/indexPriceKlines"}[price_type]
        end = end or int(time.time())
        start = start or end - INTERVAL_SECONDS[iv] * limit
        out: list[Kline] = []
        cur = start
        while cur < end:
            key = "pair" if price_type == "index" else "symbol"
            rows = await self._get(path, {key: sym, "interval": BINANCE_INTERVALS[iv], "startTime": cur * 1000,
                                          "endTime": end * 1000, "limit": 1500})
            if not rows:
                break
            out.extend(Kline(t=int(r[0]) // 1000, o=_f(r[1]), h=_f(r[2]), l=_f(r[3]), c=_f(r[4]), v=_f(r[5]),
                             q=_f(r[7])) for r in rows)
            cur = int(rows[-1][0]) // 1000 + INTERVAL_SECONDS[iv]
            if len(rows) < 1500:
                break
        return out[-limit:]

    async def depth(self, symbol: str, limit: int = 50) -> Depth:
        lim = min([x for x in (5, 10, 20, 50, 100, 500, 1000) if x >= limit] or [1000])
        d = await self._get("/fapi/v1/depth", {"symbol": to_venue(symbol, "binance"), "limit": lim})
        return Depth(symbol=norm_symbol(symbol), bids=[(_f(p), _f(q)) for p, q in d["bids"]],
                     asks=[(_f(p), _f(q)) for p, q in d["asks"]], ts=int(d.get("T") or 0), source=self.name)

    async def trades(self, symbol: str, limit: int = 100) -> list[Trade]:
        rows = await self._get("/fapi/v1/trades", {"symbol": to_venue(symbol, "binance"), "limit": min(limit, 1000)})
        sym = norm_symbol(symbol)
        return [Trade(symbol=sym, price=_f(r["price"]), qty=_f(r["qty"]), side="SELL" if r["isBuyerMaker"] else "BUY",
                      ts=int(r["time"]), notional_usdt=_f(r["quoteQty"])) for r in rows]

    async def funding(self, symbol: str) -> Funding:
        p = await self._get("/fapi/v1/premiumIndex", {"symbol": to_venue(symbol, "binance")})
        return Funding(symbol=norm_symbol(symbol), rate=_f(p.get("lastFundingRate")),
                       next_settle_ms=int(p.get("nextFundingTime") or 0), source=self.name)


# ----------------------------------------------------------------- Bybit linear
class BybitSource(_Base):
    name = "bybit"
    BASE = "https://api.bybit.com"

    @staticmethod
    def _res(p: Any) -> Any:
        if not isinstance(p, dict) or p.get("retCode") != 0:
            raise SourceError(f"bybit: API error {str(p)[:200]}")
        return p["result"]

    async def contracts(self, force: bool = False) -> list[ContractInfo]:
        r = self._res(await self._get("/v5/market/instruments-info", {"category": "linear", "limit": 1000}))
        out = [ContractInfo(symbol=norm_symbol(d["symbol"]), base=d["baseCoin"], quote=d["quoteCoin"],
                            created_ms=int(_f(d.get("launchTime"))), state=0 if d.get("status") == "Trading" else 1,
                            source=self.name)
               for d in r["list"] if d.get("quoteCoin") == "USDT" and d.get("contractType") == "LinearPerpetual"]
        self._sizes = {c.symbol: 1.0 for c in out}
        return out

    async def tickers(self) -> list[Ticker]:
        r = self._res(await self._get("/v5/market/tickers", {"category": "linear"}))
        out = []
        for d in r["list"]:
            if not d["symbol"].endswith("USDT"):
                continue
            out.append(Ticker(symbol=norm_symbol(d["symbol"]), last=_f(d["lastPrice"]),
                              change_pct=round(_f(d.get("price24hPcnt")) * 100, 4), high24=_f(d.get("highPrice24h")),
                              low24=_f(d.get("lowPrice24h")), volume_usdt=_f(d.get("turnover24h")),
                              volume_contracts=_f(d.get("volume24h")), bid=_f(d.get("bid1Price")), ask=_f(d.get("ask1Price")),
                              funding_rate=_f(d.get("fundingRate"), 0), open_interest=_f(d.get("openInterest")) or None,
                              open_interest_usdt=_f(d.get("openInterestValue")) or None,
                              index_price=_f(d.get("indexPrice")) or None, mark_price=_f(d.get("markPrice")) or None,
                              ts=int(time.time() * 1000), source=self.name))
        return out

    async def klines(self, symbol: str, interval: str = "15m", limit: int = 300,
                     start: int | None = None, end: int | None = None, price_type: str = "last") -> list[Kline]:
        sym, iv = to_venue(symbol, "bybit"), norm_interval(interval)
        path = {"last": "/v5/market/kline", "mark": "/v5/market/mark-price-kline", "index": "/v5/market/index-price-kline"}[price_type]
        end = end or int(time.time())
        start = start or end - INTERVAL_SECONDS[iv] * limit
        out: list[Kline] = []
        cur_end = end * 1000
        for _ in range(100):
            r = self._res(await self._get(path, {"category": "linear", "symbol": sym, "interval": BYBIT_INTERVALS[iv],
                                                 "start": start * 1000, "end": cur_end, "limit": 1000}))
            rows = r.get("list", [])
            if not rows:
                break
            out.extend(Kline(t=int(x[0]) // 1000, o=_f(x[1]), h=_f(x[2]), l=_f(x[3]), c=_f(x[4]),
                             v=_f(x[5]) if len(x) > 5 else 0, q=_f(x[6]) if len(x) > 6 else 0) for x in rows)
            oldest = int(rows[-1][0])
            if len(rows) < 1000 or oldest // 1000 <= start:
                break
            cur_end = oldest - 1
        out = sorted({k.t: k for k in out}.values(), key=lambda k: k.t)
        return out[-limit:]

    async def depth(self, symbol: str, limit: int = 50) -> Depth:
        r = self._res(await self._get("/v5/market/orderbook", {"category": "linear", "symbol": to_venue(symbol, "bybit"),
                                                              "limit": min(limit, 500)}))
        return Depth(symbol=norm_symbol(symbol), bids=[(_f(p), _f(q)) for p, q in r["b"]],
                     asks=[(_f(p), _f(q)) for p, q in r["a"]], ts=int(r.get("ts") or 0), source=self.name)

    async def trades(self, symbol: str, limit: int = 100) -> list[Trade]:
        r = self._res(await self._get("/v5/market/recent-trade", {"category": "linear", "symbol": to_venue(symbol, "bybit"),
                                                                 "limit": min(limit, 1000)}))
        sym = norm_symbol(symbol)
        return [Trade(symbol=sym, price=_f(x["price"]), qty=_f(x["size"]), side=x["side"].upper(), ts=int(x["time"]),
                      notional_usdt=_f(x["price"]) * _f(x["size"])) for x in r["list"]]

    async def funding(self, symbol: str) -> Funding:
        t = await self.ticker(symbol)
        return Funding(symbol=t.symbol, rate=t.funding_rate or 0.0, source=self.name)


# ----------------------------------------------------------------- TradingView (KCEX quotes)
class TradingViewKcex:
    """Real KCEX prices relayed by TradingView's public scanner (symbols ``KCEX:BTCUSDT.P``).
    Gives last/change/volume/high/low/open for KCEX perpetuals even when kcex.com is
    geo-blocked. No klines/depth/funding -> those come from a fallback venue."""
    name = "tradingview-kcex"
    is_fallback = True
    URL = "https://scanner.tradingview.com/crypto/scan"
    COLUMNS = ["close", "change", "volume", "high", "low", "open", "description"]

    def __init__(self, proxy: str = "", timeout: float = 12.0):
        self.http = Http(proxy=proxy, timeout=timeout, name=self.name)

    @staticmethod
    def parse(payload: dict) -> list[Ticker]:
        out = []
        for row in payload.get("data", []):
            s, d = row.get("s", ""), row.get("d") or []
            if not s.startswith("KCEX:") or not s.endswith(".P") or len(d) < 5 or d[0] is None:
                continue
            sym = norm_symbol(s)
            if not sym.endswith("_USDT"):
                continue
            last = _f(d[0])
            vol = _f(d[2])
            out.append(Ticker(symbol=sym, last=last, change_pct=round(_f(d[1]), 4), high24=_f(d[3]), low24=_f(d[4]),
                              volume_usdt=vol * last, volume_contracts=vol, ts=int(time.time() * 1000),
                              source="tradingview-kcex"))
        return out

    async def tickers(self, symbols: list[str] | None = None) -> list[Ticker]:
        if symbols:
            body = {"symbols": {"tickers": [to_venue(s, "tv") for s in symbols]}, "columns": self.COLUMNS}
        else:
            body = {"filter": [{"left": "exchange", "operation": "equal", "right": "KCEX"},
                               {"left": "type", "operation": "equal", "right": "swap"}],
                    "columns": self.COLUMNS, "range": [0, 2000],
                    "sort": {"sortBy": "volume", "sortOrder": "desc"}}
        p = await self.http.get_json(self.URL, method="POST", body=body)
        return self.parse(p)
