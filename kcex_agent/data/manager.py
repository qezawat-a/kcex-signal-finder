"""Pluggable data layer: KCEX primary, automatic labelled fallback.

Every call returns data whose ``source`` field tells where it came from. When it is
not ``kcex`` the alert text says ``FALLBACK: <venue>`` so the user never mistakes
another venue's price for a KCEX price.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from ..config import Settings
from ..net import RateLimited, RegionBlocked, SourceError
from ..symbols import norm_symbol
from .fallbacks import BinanceSource, BybitSource, GateSource, OkxSource, TradingViewKcex
from .kcex import KcexSource, MexcSource
from .models import Depth, Funding, Kline, Ticker, Trade
from .ws import EdgeWebSocket, deal_to_trade_from_ws  # noqa: F401  (re-export helper)

log = logging.getLogger("kcex.data")

FALLBACK_CLASSES = {"mexc": MexcSource, "gate": GateSource, "okx": OkxSource,
                    "binance": BinanceSource, "bybit": BybitSource}

REGION_HELP = ("KCEX refused this connection (geo/region block: HTTP 403 'maintenance' page). "
               "Set KCEX_PROXY=http://host:port or socks5://host:port (a VPN/proxy in an allowed region) "
               "or run the agent on a phone/PC/VPS in a region KCEX serves. Meanwhile data comes from "
               "the fallback sources and every alert is labelled FALLBACK.")


@dataclass
class SourceState:
    name: str
    ok: bool = True
    blocked: bool = False
    last_error: str = ""
    last_ok: float = 0.0
    last_fail: float = 0.0
    calls: int = 0
    failures: int = 0


@dataclass
class Status:
    primary_ok: bool
    region_blocked: bool
    active_source: str
    message: str
    sources: dict[str, Any] = field(default_factory=dict)


class DataManager:
    def __init__(self, settings: Settings, sources: list[Any] | None = None):
        self.s = settings
        if sources is not None:  # injected (tests)
            self.primary = sources[0]
            self.fallbacks = sources[1:]
            self.tv = None
        else:
            self.primary = KcexSource(settings.kcex_rest_base, settings.kcex_proxy, settings.http_timeout)
            self.fallbacks = [FALLBACK_CLASSES[n](proxy=settings.fallback_proxy, timeout=settings.http_timeout)
                              for n in settings.fallback_sources if n in FALLBACK_CLASSES]
            self.tv = TradingViewKcex(settings.fallback_proxy, settings.http_timeout) if settings.tradingview_overlay else None
        self.state: dict[str, SourceState] = {src.name: SourceState(src.name) for src in [self.primary, *self.fallbacks]}
        if self.tv:
            self.state[self.tv.name] = SourceState(self.tv.name)
        self._tick_cache: tuple[float, list[Ticker]] | None = None
        self.live: dict[str, Ticker] = {}          # WS-fed tickers (merged onto the last REST snapshot)
        self.live_ts = 0.0
        self._rest: dict[str, Ticker] = {}         # last full REST snapshot (funding, OI, bid/ask, rolling-24h open)
        self._rest_ts = 0.0
        self.ws: EdgeWebSocket | None = None
        self.trade_listeners: list = []

    # ------------------------------------------------------------ helpers
    @property
    def region_blocked(self) -> bool:
        return self.state[self.primary.name].blocked

    def _primary_due(self) -> bool:
        st = self.state[self.primary.name]
        if not st.blocked and st.failures < 3:
            return True
        return time.time() - st.last_fail > (self.s.block_recheck_seconds if st.blocked else 30)

    def _mark(self, src: Any, ok: bool, err: Exception | None = None) -> None:
        st = self.state[src.name]
        st.calls += 1
        if ok:
            st.ok, st.last_ok, st.failures, st.last_error = True, time.time(), 0, ""
            st.blocked = False
        else:
            st.last_error = str(err)[:300]
            # only connectivity problems mark a source down; a per-symbol API error or a
            # rate-limit must not push every request to the fallback venues
            msg = str(err)
            if not (isinstance(err, (RegionBlocked,)) or "network error" in msg or "non-JSON" in msg
                    or isinstance(err, asyncio.TimeoutError)):
                return
            st.ok, st.last_fail = False, time.time()
            st.failures += 1
            if isinstance(err, RegionBlocked):
                if not st.blocked:
                    log.warning("%s region-blocked: %s", src.name, err)
                st.blocked = True

    async def _call(self, method: str, *args, **kw) -> Any:
        chain = ([self.primary] if self._primary_due() else []) + self.fallbacks
        last: Exception | None = None
        for src in chain:
            fn = getattr(src, method, None)
            if fn is None:
                continue
            try:
                res = await fn(*args, **kw)
                self._mark(src, True)
                return res
            except (SourceError, asyncio.TimeoutError, KeyError, ValueError, TypeError, IndexError) as e:
                self._mark(src, False, e)
                last = e
                continue
        raise SourceError(f"all sources failed for {method}: {last}")

    # ------------------------------------------------------------ public API
    async def tickers(self, max_age: float = 5.0) -> list[Ticker]:
        if self.live and time.time() - self.live_ts < 10 and len(self.live) > 20:
            # The WS push.tickers frame carries no funding / OI / bid-ask and only the UTC+8 day
            # change, so refresh the REST snapshot about once a minute and merge it in.
            if time.time() - self._rest_ts > 60 and self._primary_due():
                try:
                    self._set_rest(await self.primary.tickers())
                    self._mark(self.primary, True)
                    for sym, t in list(self.live.items()):
                        self.live[sym] = _merge_ws_ticker(t, self._rest.get(sym), self._size(sym), refresh=True)
                except (SourceError, ValueError, KeyError, TypeError) as e:
                    self._mark(self.primary, False, e)
                    self._rest_ts = time.time()  # don't retry on every call
            return list(self.live.values())
        if self._tick_cache and time.time() - self._tick_cache[0] < max_age:
            return self._tick_cache[1]
        res: list[Ticker] | None = None
        if self._primary_due():
            try:
                res = await self.primary.tickers()
                self._mark(self.primary, True)
                self._set_rest(res)
            except (SourceError, ValueError, KeyError, TypeError) as e:
                self._mark(self.primary, False, e)
        if res is None and self.tv:
            # KCEX prices via TradingView, enriched with funding/OI from a fallback venue
            try:
                res = await self.tv.tickers()
                self._mark(self.tv, True)
                try:
                    extra = {t.symbol: t for t in await self._call_fallback("tickers")}
                    for t in res:
                        e = extra.get(t.symbol)
                        if e:
                            t.funding_rate, t.open_interest_usdt = e.funding_rate, e.open_interest_usdt
                            t.bid, t.ask = t.bid or e.bid, t.ask or e.ask
                            t.source = f"tradingview-kcex+{e.source}"
                except SourceError:
                    pass
            except (SourceError, ValueError, KeyError) as e:
                self._mark(self.tv, False, e)
                res = None
        if res is None:
            res = await self._call_fallback("tickers")
        self._tick_cache = (time.time(), res)
        return res

    def _set_rest(self, res: list[Ticker]) -> None:
        self._rest = {t.symbol: t for t in res}
        self._rest_ts = time.time()

    def _size(self, sym: str) -> float | None:
        return getattr(self.primary, "_sizes", {}).get(sym)

    async def _call_fallback(self, method: str, *a, **kw) -> Any:
        last = None
        for src in self.fallbacks:
            try:
                r = await getattr(src, method)(*a, **kw)
                self._mark(src, True)
                return r
            except (SourceError, ValueError, KeyError, TypeError, IndexError) as e:
                self._mark(src, False, e)
                last = e
        raise SourceError(f"all fallback sources failed for {method}: {last}")

    async def ticker(self, symbol: str) -> Ticker:
        symbol = norm_symbol(symbol)
        if symbol in self.live and time.time() - self.live[symbol].ts / 1000 < 15:
            return self.live[symbol]
        if not self._primary_due() and self.tv:
            try:
                t = (await self.tv.tickers([symbol]))
                if t:
                    self._mark(self.tv, True)
                    return t[0]
            except SourceError as e:
                self._mark(self.tv, False, e)
        return await self._call("ticker", symbol)

    async def klines(self, symbol: str, interval: str = "15m", limit: int = 300, start: int | None = None,
                     end: int | None = None, price_type: str = "last") -> tuple[list[Kline], str]:
        """Returns (klines, source_name). 2m/3m are aggregated from 1m candles."""
        from ..symbols import SYNTH_INTERVALS
        n = SYNTH_INTERVALS.get(interval)
        if not n:
            return await self._klines_raw(symbol, interval, limit, start, end, price_type)
        raw, src = await self._klines_raw(symbol, "1m", min(limit * n + n, 2000), start, end, price_type)
        return aggregate_klines(raw, n * 60)[-limit:], src

    async def _klines_raw(self, symbol: str, interval: str = "15m", limit: int = 300, start: int | None = None,
                          end: int | None = None, price_type: str = "last") -> tuple[list[Kline], str]:
        chain = ([self.primary] if self._primary_due() else []) + self.fallbacks
        last = None
        for src in chain:
            try:
                ks = await src.klines(symbol, interval, limit=limit, start=start, end=end, price_type=price_type)
                self._mark(src, True)
                if ks:
                    return ks, src.name
            except (SourceError, ValueError, KeyError, TypeError, IndexError) as e:
                self._mark(src, False, e)
                last = e
        raise SourceError(f"no klines for {symbol} {interval}: {last}")

    async def depth(self, symbol: str, limit: int = 50) -> Depth:
        return await self._call("depth", symbol, limit)

    async def trades(self, symbol: str, limit: int = 100) -> list[Trade]:
        return await self._call("trades", symbol, limit)

    async def funding(self, symbol: str) -> Funding:
        return await self._call("funding", symbol)

    async def funding_history(self, symbol: str, page_size: int = 20) -> list[dict]:
        return await self._call("funding_history", symbol, page_size)

    async def contracts(self) -> list:
        return await self._call("contracts")

    async def symbols(self) -> list[str]:
        return sorted(t.symbol for t in await self.tickers())

    async def status(self, probe: bool = False) -> Status:
        if probe:
            try:
                await self.primary.ping()
                await self.primary.ticker("BTC_USDT")
                self._mark(self.primary, True)
            except (SourceError, ValueError, KeyError) as e:
                self._mark(self.primary, False, e)
        p = self.state[self.primary.name]
        active = self.primary.name if p.ok and not p.blocked else next(
            (n for n, st in self.state.items() if n != self.primary.name and st.ok and st.last_ok), "none")
        if p.blocked:
            msg = REGION_HELP
        elif not p.ok:
            msg = f"KCEX unavailable ({p.last_error}); using fallback {active}."
        else:
            msg = "KCEX direct OK."
        if self.ws:
            msg += f" WS: {'connected' if self.ws.connected else 'down'}" + (
                f" (FALLBACK {self.ws.name} edge - KCEX WS refused)" if self.ws.connected and self.ws.name != "kcex" else "") + (f" ({self.ws.last_error})" if self.ws.last_error and not self.ws.connected else "")
        return Status(primary_ok=p.ok and not p.blocked, region_blocked=p.blocked, active_source=active,
                      message=msg, sources={k: vars(v) for k, v in self.state.items()})

    # ------------------------------------------------------------ websocket
    def start_ws(self, symbols_for_deals: list[str]) -> list[EdgeWebSocket]:
        """KCEX WS primary; if it's blocked we also run the MEXC edge WS (same protocol) labelled fallback."""
        sockets = []
        fb = "wss://contract.mexc.com/edge" if "mexc" in self.s.fallback_sources else ""
        k = EdgeWebSocket(self.s.kcex_ws_url, self.s.kcex_proxy, name="kcex", fallback_url=fb, fallback_name="mexc")
        k.subscribe("tickers")
        for s in symbols_for_deals:
            k.subscribe("deal", s)
        k.on_message(self._on_ws)
        self.ws = k
        sockets.append(k)
        return sockets

    async def _on_ws(self, msg: dict) -> None:
        ch = msg.get("channel")
        src = msg.get("_source", "kcex")
        if ch in ("push.tickers", "push.ticker") and src != "kcex" and not self.region_blocked:
            return  # never let another venue's WS prices override working KCEX REST prices
        if ch == "push.tickers":
            from .kcex import parse_ticker
            for d in msg.get("data") or []:
                sym = str(d.get("symbol", ""))
                if sym.endswith("_USDT"):
                    t = parse_ticker(d, src, self._size(sym))
                    self.live[sym] = _merge_ws_ticker(t, self.live.get(sym) or self._rest.get(sym), self._size(sym))
            self.live_ts = time.time()
        elif ch == "push.ticker":
            from .kcex import parse_ticker
            d = msg.get("data") or {}
            sym = d.get("symbol")
            if sym:
                t = parse_ticker(d, src, self._size(sym))
                self.live[sym] = _merge_ws_ticker(t, self.live.get(sym) or self._rest.get(sym), self._size(sym))
        elif ch == "push.deal":
            sym = msg.get("symbol", "")
            cs = getattr(self.primary, "_sizes", {}).get(sym, 1.0)
            data = msg.get("data")
            items = data if isinstance(data, list) else [data] if data else []
            if src != "kcex":
                cs = 1.0 if not self.fallbacks else (getattr(self.fallbacks[0], "_sizes", {}).get(sym) or cs)
            trades = [deal_to_trade_from_ws(x, sym, cs) for x in items]
            for t in trades:
                t.source = src
            for cb in self.trade_listeners:
                r = cb(trades)
                if asyncio.iscoroutine(r):
                    await r


def _merge_ws_ticker(t: Ticker, base: Ticker | None, contract_size: float | None, refresh: bool = False) -> Ticker:
    """Fill what a WS ticker frame lacks from ``base`` (the previous live/REST ticker).

    - 24h %: WS frames only carry ``riseFallRate`` (change since the UTC+8 day open). We keep the
      rolling-24h basis by re-pricing against the REST-derived 24h-ago open (``open24``).
    - funding, open interest, bid/ask: not in push.tickers -> carried over.
    ``refresh=True`` means ``base`` is a fresh REST snapshot and ``t`` the current live ticker:
    take the REST fields (funding, OI, open24) but keep the live price.
    """
    if base is None:
        return t
    if refresh:
        t.open24 = base.open24 if base.open24 else t.open24
        t.funding_rate = base.funding_rate if base.funding_rate is not None else t.funding_rate
        t.open_interest = base.open_interest if base.open_interest is not None else t.open_interest
        t.high24, t.low24 = base.high24 or t.high24, base.low24 or t.low24
        if base.bid or base.ask:
            t.bid, t.ask = base.bid, base.ask
    else:
        if t.open24 is None:
            t.open24 = base.open24
        if t.funding_rate is None:
            t.funding_rate = base.funding_rate
        if t.open_interest is None:
            t.open_interest = base.open_interest
        if not t.bid and not t.ask:
            t.bid, t.ask = base.bid, base.ask
        if not t.volume_usdt:
            t.volume_usdt = base.volume_usdt
    if t.open24:
        t.change_pct = round((t.last / t.open24 - 1) * 100, 4)
    elif not refresh:
        t.change_pct = base.change_pct  # unknown rolling basis: don't switch to the UTC+8 day change
    if t.open_interest is not None and contract_size:
        t.open_interest_usdt = t.open_interest * contract_size * t.last
    return t


def aggregate_klines(rows: list[Kline], sec: int) -> list[Kline]:
    """Merge 1m candles into sec-second candles aligned to sec boundaries (like exchange charts)."""
    out: list[Kline] = []
    for k in sorted(rows, key=lambda x: x.t):
        b = k.t - k.t % sec
        if out and out[-1].t == b:
            o = out[-1]
            o.h, o.l, o.c, o.v, o.q = max(o.h, k.h), min(o.l, k.l), k.c, o.v + k.v, o.q + k.q
        else:
            out.append(Kline(t=b, o=k.o, h=k.h, l=k.l, c=k.c, v=k.v, q=k.q))
    return out
