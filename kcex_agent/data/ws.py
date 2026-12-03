"""KCEX futures websocket (MEXC 'edge' protocol).

URL: wss://www.kcex.com/fapi/edge   (fallback: wss://contract.mexc.com/edge, same protocol)
Client -> server:
  {"method":"ping"}                                       every 10-20 s (server drops idle conns after ~60 s)
  {"method":"sub.tickers","param":{}}                     all tickers, ~1/s       -> channel push.tickers
  {"method":"sub.ticker","param":{"symbol":"BTC_USDT"}}   one ticker              -> push.ticker
  {"method":"sub.deal","param":{"symbol":"BTC_USDT","compress":true}}  trades     -> push.deal
  {"method":"sub.depth","param":{"symbol":"BTC_USDT","compress":true}} incr. book -> push.depth
  {"method":"sub.depth.full","param":{"symbol":"BTC_USDT","limit":20}} snapshot   -> push.depth.full
  {"method":"sub.kline","param":{"symbol":"BTC_USDT","interval":"Min15"}}         -> push.kline
  {"method":"sub.funding.rate","param":{"symbol":"BTC_USDT"}}                     -> push.funding.rate
  {"method":"sub.index.price","param":{"symbol":"BTC_USDT"}}  / sub.fair.price
Replies: {"channel":"rs.sub.<x>","data":"success"}, {"channel":"pong","data":<ms>}
Payloads may arrive gzip/deflate-compressed binary frames; we transparently decompress.

Optional dependency: ``websockets`` (pure-python fallback, works on Termux).
"""
from __future__ import annotations

import asyncio
import gzip
import json
import logging
import time
import zlib
from typing import Awaitable, Callable

from ..symbols import KCEX_INTERVALS, norm_interval, norm_symbol

log = logging.getLogger("kcex.ws")

Handler = Callable[[dict], Awaitable[None] | None]


def decode_frame(msg: bytes | str) -> dict | None:
    if isinstance(msg, (bytes, bytearray)):
        raw = bytes(msg)
        for fn in (gzip.decompress, zlib.decompress, lambda b: zlib.decompress(b, -15)):
            try:
                raw = fn(raw)
                break
            except Exception:
                continue
        msg = raw.decode("utf-8", "ignore")
    try:
        return json.loads(msg)
    except ValueError:
        return None


def sub_message(channel: str, symbol: str | None = None, interval: str | None = None, **extra) -> dict:
    param: dict = {}
    if symbol:
        param["symbol"] = norm_symbol(symbol)
    if interval:
        param["interval"] = KCEX_INTERVALS[norm_interval(interval)]
    if channel in ("deal", "depth"):
        param.setdefault("compress", True)
    param.update(extra)
    return {"method": f"sub.{channel}", "param": param}


class EdgeWebSocket:
    def __init__(self, url: str, proxy: str = "", name: str = "kcex", ping_every: float = 15.0,
                 fallback_url: str = "", fallback_name: str = "mexc"):
        self.url = url
        self.primary_url, self.primary_name = url, name
        self.fallback_url, self.fallback_name = fallback_url, fallback_name
        self.blocked_count = 0
        self.proxy = proxy
        self.name = name
        self.ping_every = ping_every
        self.subs: list[dict] = []
        self.handlers: list[Handler] = []
        self.connected = False
        self.last_msg_ts = 0.0
        self.last_error = ""
        self.blocked = False
        self._stop = asyncio.Event()

    def subscribe(self, channel: str, symbol: str | None = None, interval: str | None = None, **extra) -> None:
        m = sub_message(channel, symbol, interval, **extra)
        if m not in self.subs:
            self.subs.append(m)

    def on_message(self, h: Handler) -> None:
        self.handlers.append(h)

    def stop(self) -> None:
        self._stop.set()

    async def run_forever(self) -> None:
        try:
            import websockets  # noqa: F401
        except ImportError:
            self.last_error = "websockets package not installed - WS disabled, REST polling only"
            log.warning(self.last_error)
            return
        backoff = 2.0
        while not self._stop.is_set():
            try:
                await self._session()
                backoff = 2.0
            except Exception as e:  # noqa: BLE001
                self.connected = False
                self.last_error = f"{type(e).__name__}: {e}"
                if "403" in str(e) or "451" in str(e):
                    self.blocked = True
                    self.blocked_count += 1
                    if self.fallback_url and self.url == self.primary_url:
                        log.warning("%s ws blocked (%s) -> switching to FALLBACK %s ws", self.name, e, self.fallback_name)
                        self.url, self.name = self.fallback_url, self.fallback_name
                        backoff = 1
                    else:
                        log.warning("%s ws blocked (%s); retry in 300s", self.name, e)
                        backoff = 300
                else:
                    log.info("%s ws error %s; reconnect in %.0fs", self.name, e, backoff)
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2, 300)

    async def _session(self) -> None:
        import websockets
        kw = {"open_timeout": 10, "max_size": 2 ** 23, "ping_interval": None}
        try:
            kw["proxy"] = self.proxy or None  # websockets >= 15
        except Exception:
            pass
        try:
            conn = websockets.connect(self.url, user_agent_header="Mozilla/5.0", **kw)
        except TypeError:
            kw.pop("proxy", None)
            conn = websockets.connect(self.url, **kw)
        async with conn as ws:
            self.connected = True
            if self.url == self.primary_url:
                self.blocked = False
            for m in self.subs:
                await ws.send(json.dumps(m))
            pinger = asyncio.create_task(self._pinger(ws))
            try:
                async for raw in ws:
                    if self._stop.is_set():
                        break
                    self.last_msg_ts = time.time()
                    msg = decode_frame(raw)
                    if not msg or msg.get("channel") in ("pong",) or str(msg.get("channel", "")).startswith("rs."):
                        continue
                    msg["_source"] = self.name
                    for h in self.handlers:
                        try:
                            r = h(msg)
                            if asyncio.iscoroutine(r):
                                await r
                        except Exception:  # noqa: BLE001
                            log.exception("ws handler failed")
            finally:
                pinger.cancel()
                self.connected = False
        # periodically retry the primary KCEX endpoint after running on the fallback
        if self.url != self.primary_url and time.time() % 3600 < 60:
            self.url, self.name = self.primary_url, self.primary_name

    async def _pinger(self, ws) -> None:
        while True:
            await asyncio.sleep(self.ping_every)
            await ws.send(json.dumps({"method": "ping"}))


def deal_to_trade_from_ws(x: dict, symbol: str, contract_size: float = 1.0):
    """push.deal item {p,v,T,O,M,t} -> Trade (v is in contracts; notional uses contractSize)."""
    from .kcex import deal_to_trade
    return deal_to_trade(x, symbol, contract_size)
