"""HTTP + WebSocket API (token protected) and compact /widget/* endpoints for the
Android home-screen widgets (also usable from KWGT / Termux:Widget)."""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from typing import Any

from .. import APP_NAME, __version__
from ..agent.commands import handle_command
from ..agent.tools import TOOLS, call_tool, tool_schemas
from ..scanner import PRESETS
from ..signals import fmt_price
from ..symbols import norm_symbol
from .httpserver import HttpServer, Request, Response, WebSocket

log = logging.getLogger("kcex.api")

WIDGET_TYPES = {
    "prices": {"title": "Price list", "params": {"symbols": "BTC,ETH,SOL"}, "endpoint": "/widget/prices"},
    "coin": {"title": "Single coin (big price + sparkline)", "params": {"symbol": "BTC", "tf": "1h", "points": 48},
             "endpoint": "/widget/coin"},
    "signals": {"title": "Latest signals", "params": {"limit": 5}, "endpoint": "/widget/signals"},
    "movers": {"title": "Scanner top movers", "params": {"preset": "top_movers", "limit": 6}, "endpoint": "/widget/movers"},
    "alerts": {"title": "Recent alarms", "params": {"limit": 6}, "endpoint": "/widget/alerts"},
    "summary": {"title": "Market summary line", "params": {}, "endpoint": "/widget/summary"},
}


def _short(sym: str) -> str:
    return sym.replace("_USDT", "")


class Api:
    def __init__(self, app, llm=None):
        self.app = app
        self.llm = llm
        self.http = HttpServer(app.s.cors_origin)
        self.clients: set[WebSocket] = set()
        self._cache: dict[str, tuple[float, Any]] = {}
        self._register()
        app.notifier.add_sink("api-ws", self.broadcast)

    # ------------------------------------------------------------ auth / cache
    def auth(self, req: Request) -> None:
        tok = self.app.s.api_token
        if not tok:
            return  # open (local use) - /health and --check warn about it
        got = req.headers.get("authorization", "")
        got = got[7:] if got.lower().startswith("bearer ") else req.query.get("token", "") or req.headers.get("x-api-token", "")
        if not hmac.compare_digest(got, tok):
            raise PermissionError("invalid or missing token (Authorization: Bearer <API_TOKEN> or ?token=)")

    async def cached(self, key: str, ttl: float, coro_fn):
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        val = await coro_fn()
        self._cache[key] = (time.time(), val)
        if len(self._cache) > 500:
            self._cache = dict(list(self._cache.items())[-200:])
        return val

    async def broadcast(self, ev: dict) -> None:
        dead = []
        for ws in list(self.clients):
            await ws.send({"type": "event", "event": ev})
            if ws.closed:
                dead.append(ws)
        for d in dead:
            self.clients.discard(d)

    async def start(self) -> None:
        await self.http.start(self.app.s.host, self.app.s.port)

    # ------------------------------------------------------------ routes
    def _register(self) -> None:
        h, app = self.http, self.app

        @h.route("GET", "/")
        async def root(req: Request) -> Response:
            return Response(200, {"name": APP_NAME, "version": __version__, "docs": "/api/tools", "health": "/health",
                                  "read_only": True})

        @h.route("GET", "/health")
        async def health(req: Request) -> Response:
            st = await app.data.status()
            return Response(200, {"ok": True, "version": __version__, "kcex_direct_ok": st.primary_ok,
                                  "region_blocked": st.region_blocked, "active_source": st.active_source,
                                  "auth": bool(app.s.api_token), "uptime_s": int(time.time() - app.started)})

        @h.route("GET", "/api/tools")
        async def tools(req: Request) -> Response:
            self.auth(req)
            return Response(200, {"tools": tool_schemas()})

        @h.route("POST", "/api/tool/{name}")
        async def tool(req: Request) -> Response:
            self.auth(req)
            name = req.params["name"]
            if name not in TOOLS:
                return Response(404, {"error": f"unknown tool {name}"})
            return Response(200, {"result": await call_tool(app, name, req.json())})

        @h.route("GET", "/api/status")
        async def status(req: Request) -> Response:
            self.auth(req)
            return Response(200, await call_tool(app, "market_status", {"probe": req.query.get("probe") == "1"}))

        @h.route("GET", "/api/price")
        async def price(req: Request) -> Response:
            self.auth(req)
            return Response(200, await call_tool(app, "get_price", {"symbols": req.query.get("symbols", "BTC,ETH")}))

        @h.route("GET", "/api/tickers")
        async def tickers(req: Request) -> Response:
            self.auth(req)
            return Response(200, await call_tool(app, "top_tickers", {"sort": req.query.get("sort", "volume"),
                                                                      "limit": int(req.query.get("limit", 30)),
                                                                      "min_volume": float(req.query.get("min_volume", 0))}))

        @h.route("GET", "/api/scan")
        async def scan_get(req: Request) -> Response:
            self.auth(req)
            params = {k: _num(v) for k, v in req.query.items() if k not in ("preset", "token")}
            return Response(200, await call_tool(app, "scan", {"preset": req.query.get("preset"), "params": params}))

        @h.route("POST", "/api/scan")
        async def scan_post(req: Request) -> Response:
            self.auth(req)
            b = req.json()
            return Response(200, await call_tool(app, "scan", {"preset": b.get("preset"), "params": b.get("params") or {}}))

        @h.route("GET", "/api/indicators")
        async def ind(req: Request) -> Response:
            self.auth(req)
            return Response(200, await call_tool(app, "indicators", {"symbol": req.query.get("symbol", "BTC"),
                                                                     "timeframe": req.query.get("tf", "15m")}))

        @h.route("GET", "/api/confluence")
        async def conf(req: Request) -> Response:
            self.auth(req)
            tfs = req.query.get("tfs")
            return Response(200, await call_tool(app, "confluence", {"symbol": req.query.get("symbol", "BTC"),
                                                                     "timeframes": tfs.split(",") if tfs else None}))

        @h.route("GET", "/api/klines")
        async def kl(req: Request) -> Response:
            self.auth(req)
            return Response(200, await call_tool(app, "klines", {"symbol": req.query.get("symbol", "BTC"),
                                                                 "timeframe": req.query.get("tf", "15m"),
                                                                 "limit": int(req.query.get("limit", 100))}))

        @h.route("GET", "/api/signal")
        async def sig(req: Request) -> Response:
            self.auth(req)
            return Response(200, await call_tool(app, "signal", {"symbol": req.query.get("symbol", "BTC"),
                                                                 "strategy": req.query.get("strategy", "ema_cross"),
                                                                 "timeframe": req.query.get("tf"),
                                                                 "force": req.query.get("force") == "1"}))

        @h.route("GET", "/api/signals")
        async def sigs(req: Request) -> Response:
            self.auth(req)
            return Response(200, await call_tool(app, "open_signals", {"status": req.query.get("status"),
                                                                       "limit": int(req.query.get("limit", 30))}))

        @h.route("GET", "/api/stats")
        async def stats(req: Request) -> Response:
            self.auth(req)
            return Response(200, await call_tool(app, "signal_stats", {"days": float(req.query.get("days", 30))}))

        @h.route("GET", "/api/alerts")
        async def alerts_get(req: Request) -> Response:
            self.auth(req)
            return Response(200, await call_tool(app, "list_alerts", {"include_inactive": req.query.get("all") == "1"}))

        @h.route("POST", "/api/alerts")
        async def alerts_post(req: Request) -> Response:
            self.auth(req)
            r = await call_tool(app, "add_alert", req.json())
            return Response(201 if "id" in r else 400, r)

        @h.route("DELETE", "/api/alerts/{id}")
        async def alerts_del(req: Request) -> Response:
            self.auth(req)
            return Response(200, await call_tool(app, "delete_alert", {"id": int(req.params["id"])}))

        @h.route("GET", "/api/watchlist")
        async def wl_get(req: Request) -> Response:
            self.auth(req)
            return Response(200, await call_tool(app, "watchlist", {"name": req.query.get("name", "default")}))

        @h.route("POST", "/api/watchlist")
        async def wl_post(req: Request) -> Response:
            self.auth(req)
            b = req.json()
            return Response(200, await call_tool(app, "watchlist", {"action": b.get("action", "add"),
                                                                    "symbols": b.get("symbols", []),
                                                                    "name": b.get("name", "default")}))

        @h.route("GET", "/api/strategies")
        async def strat(req: Request) -> Response:
            self.auth(req)
            return Response(200, await call_tool(app, "list_strategies"))

        @h.route("POST", "/api/strategies")
        async def strat_post(req: Request) -> Response:
            self.auth(req)
            return Response(200, await call_tool(app, "save_strategy", req.json()))

        @h.route("POST", "/api/backtest")
        async def bt(req: Request) -> Response:
            self.auth(req)
            return Response(200, await call_tool(app, "backtest", req.json()))

        @h.route("GET", "/api/events")
        async def events(req: Request) -> Response:
            self.auth(req)
            return Response(200, app.store.events(int(req.query.get("since_id", 0)), int(req.query.get("limit", 50)),
                                                  req.query.get("kind")))

        @h.route("POST", "/api/chat")
        async def chat(req: Request) -> Response:
            self.auth(req)
            b = req.json()
            text = b.get("text") or b.get("message") or ""
            reply = await handle_command(app, text, str(b.get("chat_id", "api")), self.llm)
            return Response(200, {"reply": reply})

        @h.route("GET", "/api/summary")
        async def summary(req: Request) -> Response:
            self.auth(req)
            return Response(200, {"text": await app.daily_summary()})

        # ------------------------------------------------------------ widgets
        @h.route("GET", "/widget/types")
        async def w_types(req: Request) -> Response:
            self.auth(req)
            return Response(200, {"types": WIDGET_TYPES, "presets": list(PRESETS), "saved": app.store.widgets()})

        @h.route("POST", "/widget/config")
        async def w_cfg(req: Request) -> Response:
            self.auth(req)
            b = req.json()
            if b.get("delete"):
                return Response(200, {"deleted": app.store.widget_delete(str(b["id"]))})
            if b.get("type") not in WIDGET_TYPES:
                return Response(400, {"error": f"type must be one of {list(WIDGET_TYPES)}"})
            app.store.widget_save(str(b.get("id") or int(time.time() * 1000)), b["type"], b.get("config") or {})
            return Response(200, {"saved": app.store.widgets()})

        @h.route("GET", "/widget/prices")
        async def w_prices(req: Request) -> Response:
            self.auth(req)
            syms = [norm_symbol(s) for s in (req.query.get("symbols") or ",".join(app.store.watchlist()) or "BTC,ETH,SOL").split(",") if s]
            return Response(200, await self.cached(f"wp:{','.join(syms)}", 5, lambda: self.widget_prices(syms)))

        @h.route("GET", "/widget/coin")
        async def w_coin(req: Request) -> Response:
            self.auth(req)
            sym = norm_symbol(req.query.get("symbol", "BTC"))
            tf = req.query.get("tf", "1h")
            pts = min(int(req.query.get("points", 48)), 200)
            return Response(200, await self.cached(f"wc:{sym}:{tf}:{pts}", 10, lambda: self.widget_coin(sym, tf, pts)))

        @h.route("GET", "/widget/signals")
        async def w_signals(req: Request) -> Response:
            self.auth(req)
            lim = int(req.query.get("limit", 5))
            rows = app.store.signals(limit=lim, status=req.query.get("status"))
            now = time.time()
            return Response(200, {"t": int(now), "items": [
                {"id": r["id"], "s": _short(r["symbol"]), "side": r["side"], "tf": r["timeframe"], "st": r["strategy"],
                 "e": fmt_price(r["entry"]), "sl": fmt_price(r["sl"]), "tp": fmt_price(r["tp1"]), "rr": r["rr"],
                 "sc": round(r["score"] or 0), "status": r["status"], "age_m": int((now - r["ts"]) / 60),
                 "fb": (r["source"] or "kcex") not in ("kcex",), "src": r["source"]} for r in rows]})

        @h.route("GET", "/widget/movers")
        async def w_movers(req: Request) -> Response:
            self.auth(req)
            preset = req.query.get("preset", "top_movers")
            lim = int(req.query.get("limit", 6))
            ttl = 15 if PRESETS.get(preset, {}).get("kline_checks") is False else 60
            return Response(200, await self.cached(f"wm:{preset}:{lim}", ttl, lambda: self.widget_movers(preset, lim)))

        @h.route("GET", "/widget/alerts")
        async def w_alerts(req: Request) -> Response:
            self.auth(req)
            rows = app.store.events(int(req.query.get("since_id", 0)), int(req.query.get("limit", 6)))
            return Response(200, {"t": int(time.time()), "last_id": rows[0]["id"] if rows else int(req.query.get("since_id", 0)),
                                  "items": [{"id": r["id"], "title": r["title"], "body": r["body"], "ts": int(r["ts"]),
                                             "level": r["level"], "kind": r["kind"], "s": _short(r["symbol"] or "")} for r in rows]})

        @h.route("GET", "/widget/summary")
        async def w_summary(req: Request) -> Response:
            self.auth(req)

            async def mk():
                ts = await app.data.tickers()
                m = {t.symbol: t for t in ts}
                parts = [f"{_short(s)} {fmt_price(m[s].last)} {m[s].change_pct:+.1f}%" for s in ("BTC_USDT", "ETH_USDT") if s in m]
                src = ts[0].source if ts else "none"
                return {"t": int(time.time()), "text": " · ".join(parts), "src": src, "fb": src != "kcex"}
            return Response(200, await self.cached("wsum", 10, mk))

        @h.ws("/ws")
        async def ws_handler(req: Request, ws: WebSocket) -> None:
            try:
                self.auth(req)
            except PermissionError as e:
                await ws.send({"type": "error", "error": str(e)})
                return
            self.clients.add(ws)
            await ws.send({"type": "hello", "name": APP_NAME, "version": __version__})
            try:
                while True:
                    msg = await ws.recv()
                    if msg is None:
                        break
                    try:
                        m = json.loads(msg)
                    except ValueError:
                        m = {"chat": msg}
                    rid = m.get("id")
                    try:
                        if "tool" in m:
                            res = await call_tool(app, m["tool"], m.get("args") or {})
                            await ws.send({"type": "result", "id": rid, "result": res})
                        elif "chat" in m:
                            reply = await handle_command(app, m["chat"], str(m.get("chat_id", "ws")), self.llm)
                            await ws.send({"type": "reply", "id": rid, "reply": reply})
                        elif m.get("op") == "ping":
                            await ws.send({"type": "pong", "t": time.time()})
                    except Exception as e:  # noqa: BLE001
                        await ws.send({"type": "error", "id": rid, "error": f"{type(e).__name__}: {e}"})
            finally:
                self.clients.discard(ws)

    # ------------------------------------------------------------ widget builders
    async def widget_prices(self, syms: list[str]) -> dict:
        ts = {t.symbol: t for t in await self.app.data.tickers()}
        items, src = [], ""
        for s in syms:
            t = ts.get(s)
            if not t:
                try:
                    t = await self.app.data.ticker(s)
                except Exception:  # noqa: BLE001
                    items.append({"s": _short(s), "p": "-", "c": 0, "pr": None, "err": True})
                    continue
            src = src or t.source
            items.append({"s": _short(s), "p": fmt_price(t.last), "pr": t.last, "c": round(t.change_pct, 2),
                          "f": None if t.funding_rate is None else round(t.funding_rate * 100, 4),
                          "v": f"{t.volume_usdt / 1e6:.0f}M"})
        return {"t": int(time.time()), "src": src or "none", "fb": bool(src) and src != "kcex", "items": items}

    async def widget_coin(self, sym: str, tf: str, pts: int) -> dict:
        t = await self.app.data.ticker(sym)
        ks, ksrc = await self.app.data.klines(sym, tf, limit=max(pts, 60))
        closes = [k.c for k in ks][-pts:]
        lo, hi = (min(closes), max(closes)) if closes else (0, 1)
        spark = [round((c - lo) / (hi - lo), 4) if hi > lo else 0.5 for c in closes]
        from ..indicators import rsi
        r = rsi([k.c for k in ks], 14)
        return {"t": int(time.time()), "s": _short(sym), "symbol": sym, "p": fmt_price(t.last), "pr": t.last,
                "c": round(t.change_pct, 2), "h": fmt_price(t.high24), "l": fmt_price(t.low24),
                "v": f"{t.volume_usdt / 1e6:.0f}M", "f": None if t.funding_rate is None else round(t.funding_rate * 100, 4),
                "tf": tf, "spark": spark, "spark_lo": fmt_price(lo), "spark_hi": fmt_price(hi),
                "rsi": round(r[-1], 1) if r and r[-1] is not None else None,
                "src": t.source, "fb": t.source != "kcex" or ksrc != "kcex", "ksrc": ksrc}

    async def widget_movers(self, preset: str, lim: int) -> dict:
        res = await self.app.scanner.scan({"top": lim}, preset)
        return {"t": int(time.time()), "preset": preset, "src": res["source"], "fb": res["fallback"], "items": [
            {"s": _short(h.symbol), "p": fmt_price(h.last), "c": round(h.change_pct, 2), "sc": round(h.score),
             "b": h.bias, "tags": h.tags[:3], "v": f"{h.volume_usdt / 1e6:.0f}M"} for h in res["_objs"][:lim]]}


def _num(v: str) -> Any:
    if v.lower() in ("true", "false"):
        return v.lower() == "true"
    try:
        return float(v) if "." in v or "e" in v.lower() else int(v)
    except ValueError:
        if "," in v:
            return v.split(",")
        return v
