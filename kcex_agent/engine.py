"""App container + background loops (alerts, scanner, signal tracking, OI snapshots,
daily summary) + notification fan-out."""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time
from typing import Any, Awaitable, Callable

from .alerts import AlertEngine, Fire
from .config import Settings
from .data.manager import DataManager
from .scanner import Scanner
from .signals import SignalService, fmt_price
from .storage import Store

log = logging.getLogger("kcex.engine")

Sink = Callable[[dict], Awaitable[None]]


class Notifier:
    """Stores every notification (Android app / widgets poll it) and pushes to sinks
    (Telegram, Slack, API websocket clients)."""

    def __init__(self, store: Store):
        self.store = store
        self.sinks: list[tuple[str, Sink]] = []

    def add_sink(self, name: str, sink: Sink) -> None:
        self.sinks.append((name, sink))

    async def send(self, kind: str, title: str, body: str, symbol: str = "", level: str = "info",
                   dedup: str = "", source: str = "", data: dict | None = None) -> dict:
        eid = self.store.event_add(kind, symbol, title, body, level, dedup, source, data)
        ev = {"id": eid, "ts": time.time(), "kind": kind, "symbol": symbol, "title": title, "body": body,
              "level": level, "source": source, "data": data or {}}
        for name, sink in self.sinks:
            try:
                await sink(ev)
            except Exception as e:  # noqa: BLE001
                log.warning("sink %s failed: %s", name, e)
        return ev

    async def fire(self, f: Fire) -> dict:
        return await self.send(f.kind, f.title, f.body, f.symbol, f.level, f.dedup, f.source, f.data)


class App:
    def __init__(self, settings: Settings | None = None, store: Store | None = None, data: DataManager | None = None):
        self.s = settings or Settings.from_env()
        self.store = store or Store(self.s.db_path)
        self.data = data or DataManager(self.s)
        self.scanner = Scanner(self.data, self.store, self.s)
        self.signals = SignalService(self.data, self.store, self.s)
        self.alerts = AlertEngine(self.data, self.store, self.scanner, self.signals, self.s)
        self.notifier = Notifier(self.store)
        self.data.trade_listeners.append(self.alerts.on_trades)
        self.started = time.time()
        self._tasks: list[asyncio.Task] = []
        self.loop_stats: dict[str, Any] = {}

    # --------------------------------------------------------------- settings at runtime
    def runtime(self, key: str, default: Any) -> Any:
        return self.store.get(f"rt:{key}", default)

    def set_runtime(self, key: str, value: Any) -> None:
        self.store.set(f"rt:{key}", value)

    # --------------------------------------------------------------- loops
    async def start(self, ws: bool = True) -> None:
        self._tasks.append(asyncio.create_task(self._loop("alerts", self._alert_tick, lambda: self.s.alert_interval)))
        self._tasks.append(asyncio.create_task(self._loop("snapshots", self._snapshot_tick, lambda: 300)))
        self._tasks.append(asyncio.create_task(self._loop("tracker", self._track_tick, lambda: 120)))
        self._tasks.append(asyncio.create_task(self._loop("scanner", self._scan_tick,
                                                          lambda: max(15, int(self.runtime("scan_interval", self.s.scan_interval))))))
        self._tasks.append(asyncio.create_task(self._loop("daily", self._daily_tick, lambda: 60)))
        if ws and self.s.kcex_ws_enabled:
            wl = self.store.watchlist() or ["BTC_USDT", "ETH_USDT"]
            for sock in self.data.start_ws(wl[:30]):
                self._tasks.append(asyncio.create_task(sock.run_forever()))

    async def stop(self) -> None:
        if self.data.ws:
            self.data.ws.stop()
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _loop(self, name: str, fn: Callable[[], Awaitable[Any]], interval: Callable[[], float]) -> None:
        await asyncio.sleep(2)
        while True:
            t0 = time.time()
            try:
                await fn()
                self.loop_stats[name] = {"ok": True, "last": t0, "took": round(time.time() - t0, 2)}
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.loop_stats[name] = {"ok": False, "last": t0, "error": str(e)[:200]}
                log.warning("loop %s failed: %s", name, e)
            await asyncio.sleep(max(1.0, interval() - (time.time() - t0)))

    async def _alert_tick(self) -> None:
        for f in await self.alerts.check_all():
            await self.notifier.fire(f)

    async def _snapshot_tick(self) -> None:
        ts = await self.data.tickers()
        self.store.oi_add_many([(t.symbol, t.open_interest_usdt or 0.0, t.last, t.volume_usdt) for t in ts
                                if t.open_interest_usdt])
        st = await self.data.status()
        was = self.runtime("region_blocked", False)
        if st.region_blocked != was:
            self.set_runtime("region_blocked", st.region_blocked)
            await self.notifier.send("system", "KCEX region block" if st.region_blocked else "KCEX reachable again",
                                     st.message, level="warn" if st.region_blocked else "info", dedup=f"sys:block:{st.region_blocked}")

    async def _track_tick(self) -> None:
        for ev in await self.signals.track():
            r = ev.get("result_r") or 0
            await self.notifier.send("signal_result", f"{'✅' if r > 0 else '❌'} {ev['symbol']} {ev['side']} {ev['status'].upper()}",
                                     f"{ev['strategy']} {ev['timeframe']} signal #{ev['id']} closed {ev['status']} "
                                     f"({r:+.2f}R). Entry {fmt_price(ev['entry'])}.", ev["symbol"], dedup=f"sig:{ev['id']}:{ev['status']}",
                                     source=ev.get("source", ""))

    async def _scan_tick(self) -> None:
        if not self.runtime("auto_scan", self.s.auto_scan):
            return
        res = await self.scanner.scan({"min_score": self.runtime("min_signal_score", self.s.min_signal_score) / 2}, "best_setups")
        min_score = float(self.runtime("min_signal_score", self.s.min_signal_score))
        for h in res["_objs"][:5]:
            if h.bias == "NEUTRAL":
                continue
            from .symbols import parse_intervals
            strat = "ema_cross"
            sig = None
            for tf in parse_intervals(self.s.scan_timeframe, res["timeframe"]):
                try:
                    r = await self.signals.evaluate(h.symbol, strat, tf, record=False, force=True)
                except Exception as e:  # noqa: BLE001
                    log.debug("auto-scan %s %s failed: %s", h.symbol, tf, e)
                    continue
                cand = r["signal"]
                # the scanner's bias (from the tags we print) and the signal side must agree;
                # before, a SHORT-leaning setup could go out as a LONG signal and vice versa
                if cand is None or cand["side"] != h.bias:
                    continue
                if cand["score"] >= min_score and (sig is None or cand["score"] > sig["score"]):
                    sig = cand
            if sig is None:
                continue
            dedup = f"auto:{h.symbol}:{sig['side']}"
            if not self.alerts.allow(dedup, self.s.alert_cooldown):
                continue
            sig["strategy"] = "auto_scan"
            sig["id"] = self.store.signal_add(sig)
            from .signals import format_signal
            await self.notifier.send("signal", f"🎯 {h.symbol} {sig['side']} score {sig['score']:.0f}",
                                     format_signal(sig) + f"\nTags: {' '.join(h.tags[:8])}", h.symbol, "alert", dedup,
                                     sig["source"], {"signal": sig})

    async def _daily_tick(self) -> None:
        hour = int(self.runtime("daily_summary_hour", self.s.daily_summary_hour))
        if hour < 0:
            return
        try:
            from zoneinfo import ZoneInfo
            now = dt.datetime.now(ZoneInfo(self.s.tz))
        except Exception:  # noqa: BLE001
            now = dt.datetime.now()
        key = now.strftime("%Y-%m-%d")
        if now.hour == hour and self.store.get("daily_sent") != key:
            self.store.set("daily_sent", key)
            text = await self.daily_summary()
            await self.notifier.send("daily", "📅 KCEX daily summary", text, level="info", dedup=f"daily:{key}")

    async def daily_summary(self) -> str:
        ts = await self.data.tickers()
        src = ts[0].source if ts else "none"
        liquid = [t for t in ts if t.volume_usdt >= self.s.min_volume_usdt]
        g = sorted(liquid, key=lambda t: t.change_pct, reverse=True)[:5]
        l_ = sorted(liquid, key=lambda t: t.change_pct)[:5]
        v = sorted(ts, key=lambda t: t.volume_usdt, reverse=True)[:5]
        f = sorted([t for t in liquid if t.funding_rate is not None], key=lambda t: abs(t.funding_rate or 0), reverse=True)[:5]
        btc = next((t for t in ts if t.symbol == "BTC_USDT"), None)
        st = self.signals.stats(days=1)
        lines = [f"Source: {src}{'' if src == 'kcex' else ' (FALLBACK)'} · {len(ts)} perpetuals"]
        if btc:
            lines.append(f"BTC {fmt_price(btc.last)} ({btc.change_pct:+.2f}%)")
        lines.append("Top gainers: " + ", ".join(f"{t.symbol.split('_')[0]} {t.change_pct:+.1f}%" for t in g))
        lines.append("Top losers: " + ", ".join(f"{t.symbol.split('_')[0]} {t.change_pct:+.1f}%" for t in l_))
        lines.append("Volume: " + ", ".join(f"{t.symbol.split('_')[0]} ${t.volume_usdt / 1e6:.0f}M" for t in v))
        lines.append("Funding extremes: " + ", ".join(f"{t.symbol.split('_')[0]} {(t.funding_rate or 0) * 100:+.3f}%" for t in f))
        wl = self.store.watchlist()
        if wl:
            m = {t.symbol: t for t in ts}
            lines.append("Watchlist: " + ", ".join(f"{s.split('_')[0]} {fmt_price(m[s].last)} ({m[s].change_pct:+.1f}%)"
                                                   for s in wl if s in m))
        lines.append(f"Signals 24h: {st['total']} (closed {st['closed']}, winrate {st['winrate'] if st['winrate'] is not None else '-'}%)")
        return "\n".join(lines)
