"""Alarms: price / change / indicator (DSL) / scanner / funding / whale / strategy / listing.

Quiet by default: only alerts the user created fire, plus auto-scanner signals above
MIN_SIGNAL_SCORE when AUTO_SCAN=true. Every fire passes a cooldown + dedup gate.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from .dsl import Rule
from .indicators import Series
from .signals import fmt_price
from .symbols import norm_interval, norm_symbol

log = logging.getLogger("kcex.alerts")

ALERT_KINDS = {
    "price": "params: {op: '>='|'<='|'cross', value: float}",
    "move": "params: {pct: float, window_s: 300}  - price moved ±pct% within window",
    "change": "params: {op: '>='|'<=', value: float}  - 24h % change",
    "indicator": "params: {condition: DSL, timeframe: '15m', on_close: true}",
    "scanner": "params: {preset: 'breakouts'|..., or any scan params}  symbol='*'",
    "funding": "params: {abs_min: 0.0005}  (0.05%)",
    "whale": "params: {min_usdt: 250000}  (needs WS)",
    "strategy": "params: {strategy: 'ema_cross', timeframe: '15m'}",
    "listing": "params: {}  - new KCEX perpetual listed (symbol='*')",
    "oi": "params: {pct: 5, window_s: 3600}  - open-interest change",
}


@dataclass
class Fire:
    alert_id: int | None
    kind: str
    symbol: str
    title: str
    body: str
    dedup: str
    level: str = "alert"
    source: str = "kcex"
    data: dict = field(default_factory=dict)


class AlertEngine:
    def __init__(self, data, store, scanner=None, signals=None, settings=None):
        self.data = data
        self.store = store
        self.scanner = scanner
        self.signals = signals
        self.s = settings
        self._prev_price: dict[str, float] = {}
        self._price_hist: dict[str, list[tuple[float, float]]] = {}
        self.whale_buffer: list = []

    # ---------------------------------------------------------------- gate
    def allow(self, dedup: str, cooldown: float) -> bool:
        """Cooldown/dedup gate: same dedup key cannot fire again within `cooldown` seconds."""
        return time.time() - self.store.last_event_ts(dedup) >= cooldown

    def symbols_for(self, sym: str) -> list[str] | None:
        if sym in ("*", "", None):
            return None
        if sym.startswith("wl:"):
            return self.store.watchlist(sym[3:] or "default")
        return [norm_symbol(x) for x in sym.split(",")]

    # ---------------------------------------------------------------- run
    async def check_all(self) -> list[Fire]:
        alerts = self.store.alerts(active_only=True)
        if not alerts:
            return []
        tickers = {t.symbol: t for t in await self.data.tickers()}
        now = time.time()
        for sym, t in tickers.items():
            h = self._price_hist.setdefault(sym, [])
            h.append((now, t.last))
            while h and now - h[0][0] > 3700:
                h.pop(0)
        fires: list[Fire] = []
        for a in alerts:
            try:
                fs = await self.check(a, tickers)
            except Exception as e:  # noqa: BLE001
                log.warning("alert %s failed: %s", a["id"], e)
                continue
            for f in fs:
                if self.allow(f.dedup, a["cooldown"] if not a["once"] else 0):
                    fires.append(f)
                    self.store.alert_fired(a["id"], deactivate=bool(a["once"]))
                    if a["once"]:
                        break
        for sym, t in tickers.items():
            self._prev_price[sym] = t.last
        return fires

    async def check(self, a: dict, tickers: dict) -> list[Fire]:
        kind, p, aid = a["kind"], a["params"], a["id"]
        syms = self.symbols_for(a["symbol"])
        note = f" - {a['note']}" if a.get("note") else ""
        out: list[Fire] = []
        if kind in ("price", "change", "move", "funding", "oi"):
            for sym in syms or list(tickers):
                t = tickers.get(sym)
                if not t:
                    continue
                src = "" if t.source == "kcex" else f" [FALLBACK:{t.source}]"
                if kind == "price":
                    v, op = float(p["value"]), p.get("op", ">=")
                    prev = self._prev_price.get(sym)
                    hit = (op == ">=" and t.last >= v) or (op == "<=" and t.last <= v) or (
                        op == "cross" and prev is not None and (prev - v) * (t.last - v) < 0)
                    if hit:
                        out.append(Fire(aid, kind, sym, f"🔔 {sym} {op} {fmt_price(v)}",
                                        f"{sym} price {fmt_price(t.last)} ({t.change_pct:+.2f}% 24h){note}{src}",
                                        f"a{aid}:{sym}", source=t.source, data={"price": t.last}))
                elif kind == "change":
                    v, op = float(p["value"]), p.get("op", ">=")
                    if (op == ">=" and t.change_pct >= v) or (op == "<=" and t.change_pct <= v):
                        out.append(Fire(aid, kind, sym, f"📈 {sym} 24h {t.change_pct:+.2f}%",
                                        f"{sym} {fmt_price(t.last)} 24h change {t.change_pct:+.2f}% {op} {v}%{note}{src}",
                                        f"a{aid}:{sym}", source=t.source))
                elif kind == "move":
                    pct, win = float(p.get("pct", 3)), float(p.get("window_s", 300))
                    h = [x for x in self._price_hist.get(sym, []) if time.time() - x[0] <= win]
                    if len(h) >= 2 and h[0][1]:
                        mv = (t.last / h[0][1] - 1) * 100
                        if abs(mv) >= pct:
                            out.append(Fire(aid, kind, sym, f"⚡ {sym} {mv:+.2f}% in {int(win // 60)}m",
                                            f"{sym} moved {mv:+.2f}% to {fmt_price(t.last)} within {int(win)}s{note}{src}",
                                            f"a{aid}:{sym}", source=t.source))
                elif kind == "funding":
                    th = float(p.get("abs_min", 0.0005))
                    if t.funding_rate is not None and abs(t.funding_rate) >= th:
                        out.append(Fire(aid, kind, sym, f"💸 {sym} funding {t.funding_rate * 100:+.3f}%",
                                        f"{sym} funding {t.funding_rate * 100:+.4f}% per period (|x| ≥ {th * 100:.3f}%){note}{src}",
                                        f"a{aid}:{sym}:{'p' if t.funding_rate > 0 else 'n'}", source=t.source))
                elif kind == "oi":
                    ch = self.store.oi_change(sym, float(p.get("window_s", 3600)))
                    if ch is not None and abs(ch) >= float(p.get("pct", 5)):
                        out.append(Fire(aid, kind, sym, f"📊 {sym} OI {ch:+.1f}%",
                                        f"{sym} open interest {ch:+.1f}% in {int(float(p.get('window_s', 3600)) // 60)}m, "
                                        f"price {fmt_price(t.last)} ({t.change_pct:+.2f}%){note}{src}",
                                        f"a{aid}:{sym}", source=t.source))
        elif kind == "indicator":
            rule = Rule(p["condition"])
            tf = norm_interval(p.get("timeframe", "15m"))
            for sym in syms or []:
                ks, src = await self.data.klines(sym, tf, limit=max(300, rule.warmup() + 20))
                s = Series(ks)
                i = len(s) - (2 if p.get("on_close", True) else 1)
                if rule.at(s, i):
                    lbl = "" if src == "kcex" else f" [FALLBACK:{src}]"
                    out.append(Fire(aid, kind, sym, f"📐 {sym} {tf}: {p['condition']}",
                                    f"{sym} {tf} condition true at {fmt_price(s.c[-1])}{note}{lbl}",
                                    f"a{aid}:{sym}:{s.t[i]}", source=src))
        elif kind == "strategy" and self.signals is not None:
            for sym in syms or []:
                r = await self.signals.evaluate(sym, p.get("strategy", "ema_cross"), p.get("timeframe"), record=True)
                sig = r.get("signal")
                if sig and not sig.get("duplicate"):
                    out.append(Fire(aid, kind, sym, f"🎯 {sym} {sig['side']} ({sig['strategy']})", r["text"],
                                    f"a{aid}:{sym}:{sig['side']}:{sig['meta'].get('bar_time')}", source=sig["source"],
                                    data={"signal": sig}))
        elif kind == "scanner" and self.scanner is not None:
            params = {k: v for k, v in p.items() if k != "preset"}
            if syms:
                params["symbols"] = syms
            res = await self.scanner.scan(params, p.get("preset"))
            for h in res["_objs"]:
                out.append(Fire(aid, kind, h.symbol, f"🔎 {p.get('preset') or 'scan'}: {h.symbol}", h.line() + note,
                                f"a{aid}:{h.symbol}", source=h.source, data={"hit": h.to_dict()}))
        elif kind == "listing":
            # own "known" set: Store.mark_seen() is also called by every scanner run, which used to
            # swallow new symbols before this alarm ever saw them
            known = set(self.store.get("listing_alert_known", []) or [])
            cur = set(tickers)
            new = (cur - known) if known else set()
            if not known or new:
                self.store.set("listing_alert_known", sorted(known | cur))
            for sym in new:
                out.append(Fire(aid, kind, sym, f"🆕 New KCEX listing: {sym}", f"{sym} just appeared on KCEX futures{note}",
                                f"a{aid}:{sym}", source=tickers[sym].source))
        elif kind == "whale":
            th = float(p.get("min_usdt", self.s.whale_usdt if self.s else 250000))
            buf, self.whale_buffer = self.whale_buffer, []
            for tr in buf:
                if tr.notional_usdt >= th and (syms is None or tr.symbol in syms):
                    out.append(Fire(aid, kind, tr.symbol, f"🐋 {tr.symbol} {tr.side} ${tr.notional_usdt / 1e3:,.0f}K",
                                    f"{tr.symbol} {tr.side} {tr.qty:g} contracts @ {fmt_price(tr.price)} "
                                    f"= ${tr.notional_usdt:,.0f}{note}" + ("" if tr.source == "kcex" else f" [FALLBACK:{tr.source}]"),
                                    f"a{aid}:{tr.symbol}:{tr.ts}", source=tr.source))
        return out

    def on_trades(self, trades: list) -> None:
        th = (self.s.whale_usdt if self.s else 250000) / 5
        self.whale_buffer.extend(t for t in trades if t.notional_usdt >= th)
        if len(self.whale_buffer) > 5000:
            self.whale_buffer = self.whale_buffer[-2000:]


def parse_alert_text(text: str) -> tuple[str, str, dict]:
    """Quick syntax for chat/CLI:
       'BTC > 65000' | 'eth < 1500' | 'sol cross 150' | 'btc move 2% 5m' | 'btc 15m rsi(14) < 30'
       'funding 0.1%' | 'whale 500k' | 'listing' | 'scan breakouts' | 'btc strategy ema_cross 1h' | 'btc oi 5%'
    """
    import re
    t = text.strip()
    low = t.lower()
    m = re.match(r"^(\S+)\s*(>=|<=|>|<|cross)\s*([\d.,]+)$", low)
    if m:
        op = {">": ">=", "<": "<="}.get(m.group(2), m.group(2))
        return "price", norm_symbol(m.group(1)), {"op": op, "value": float(m.group(3).replace(",", ""))}
    m = re.match(r"^(\S+)\s+move\s+([\d.]+)%?\s*(\d+)?\s*([smh])?$", low)
    if m:
        mult = {"s": 1, "m": 60, "h": 3600}[m.group(4) or "m"]
        return "move", norm_symbol(m.group(1)), {"pct": float(m.group(2)), "window_s": int(m.group(3) or 5) * mult}
    m = re.match(r"^funding\s+([\d.]+)%?(?:\s+(\S+))?$", low)
    if m:
        return "funding", norm_symbol(m.group(2)) if m.group(2) else "*", {"abs_min": float(m.group(1)) / 100}
    m = re.match(r"^whale\s+([\d.]+)\s*([km])?(?:\s+(\S+))?$", low)
    if m:
        mult = {"k": 1e3, "m": 1e6, None: 1}[m.group(2)]
        return "whale", norm_symbol(m.group(3)) if m.group(3) else "*", {"min_usdt": float(m.group(1)) * mult}
    if low == "listing" or low == "listings":
        return "listing", "*", {}
    m = re.match(r"^scan\s+(\S+)$", low)
    if m:
        return "scanner", "*", {"preset": m.group(1)}
    m = re.match(r"^(\S+)\s+strategy\s+(\S+)(?:\s+(\S+))?$", low)
    if m:
        tf = m.group(3)
        if tf is None:
            from .strategies import BUILTIN
            tf = BUILTIN.get(m.group(2), {}).get("timeframe", "15m")  # presets use their own timeframe
        return "strategy", norm_symbol(m.group(1)), {"strategy": m.group(2), "timeframe": tf}
    m = re.match(r"^(\S+)\s+oi\s+([\d.]+)%?(?:\s+(\d+)([mh]))?$", low)
    if m:
        w = int(m.group(3) or 60) * (60 if (m.group(4) or "m") == "m" else 3600)
        return "oi", norm_symbol(m.group(1)), {"pct": float(m.group(2)), "window_s": w}
    m = re.match(r"^(\S+)\s+(1m|5m|15m|30m|1h|4h|8h|1d|1w)\s+(.+)$", t, re.I)
    if m:
        cond = m.group(3)
        Rule(cond)  # validate
        return "indicator", norm_symbol(m.group(1)), {"condition": cond, "timeframe": m.group(2).lower(), "on_close": True}
    raise ValueError("could not parse alert. Examples: 'BTC > 65000', 'eth move 2% 5m', 'btc 15m rsi(14) < 30', "
                     "'funding 0.1%', 'whale 500k', 'scan breakouts', 'sol strategy ema_cross 1h', 'btc oi 5% 60m'")
