"""Signal generation, recording and outcome tracking (paper / accuracy only - no trades)."""
from __future__ import annotations

import json
import time
from typing import Any

from .indicators import Series
from .strategies import Strategy, get_strategy, BUILTIN
from .symbols import INTERVAL_SECONDS, norm_interval, norm_symbol


def fmt_price(x: float | None) -> str:
    if x is None:
        return "-"
    a = abs(x)
    if a >= 1000:
        return f"{x:,.1f}"
    if a >= 1:
        return f"{x:.4f}".rstrip("0").rstrip(".")
    return f"{x:.8f}".rstrip("0").rstrip(".")


def format_signal(sig: dict) -> str:
    src = sig.get("source") or "kcex"
    label = "" if src == "kcex" else f"\n⚠️ FALLBACK data: {src} (not KCEX prices)"
    arrow = "🟢 LONG" if sig["side"] == "LONG" else "🔴 SHORT"
    return (f"{arrow} {sig['symbol']} · {sig['timeframe']} · {sig['strategy']} · score {sig.get('score', 0):.0f}\n"
            f"Entry {fmt_price(sig['entry'])} | SL {fmt_price(sig['sl'])} | TP1 {fmt_price(sig['tp1'])} | "
            f"TP2 {fmt_price(sig['tp2'])} | R:R {sig.get('rr', 0):.2f}\n"
            f"(informational only - no trade placed){label}")


class SignalService:
    def __init__(self, data, store, settings=None):
        self.data = data
        self.store = store
        self.s = settings

    async def evaluate(self, symbol: str, strategy: Any = "ema_cross", timeframe: str | None = None,
                       record: bool = True, force: bool = False, score: float | None = None) -> dict:
        """Run a strategy on the latest bars. Returns {'signal': dict|None, ...}.
        force=True returns suggested levels in the direction of the confluence even without a trigger."""
        strat: Strategy = get_strategy(strategy, self.store)
        tf = norm_interval(timeframe or strat.timeframe)
        sym = norm_symbol(symbol)
        ks, src = await self.data.klines(sym, tf, limit=strat.lookback(INTERVAL_SECONDS[tf]))
        s = Series(ks)
        # evaluate on the last CLOSED bar to avoid repainting
        i = len(s) - 2 if len(s) > 2 else len(s) - 1
        side = strat.signal_at(s, i)
        if not side and not force:
            return {"symbol": sym, "timeframe": tf, "strategy": strat.name, "signal": None, "source": src,
                    "close": s.c[-1]}
        if not side:
            from .scanner import confluence
            conf = await confluence(self.data, sym, [tf])
            side = "LONG" if conf["score"] >= 0 else "SHORT"
            score = score if score is not None else abs(conf["score"])
        lv = strat.levels(s, len(s) - 1, side)
        lv["entry"] = s.c[-1]
        if score is None:
            score = await self._score(sym, side, tf)
        sig = {"ts": time.time(), "symbol": sym, "side": side, "timeframe": tf, "strategy": strat.name,
               "score": round(score, 1), "entry": lv["entry"], "sl": lv["sl"], "tp1": lv["tp1"], "tp2": lv["tp2"],
               "rr": lv["rr"], "source": src, "expires": time.time() + INTERVAL_SECONDS[tf] * strat.max_bars,
               "meta": {"atr": lv["atr"], "triggered": bool(strat.signal_at(s, i)), "bar_time": s.t[i]}}
        if record and self.store is not None:
            if force or not self.store.recent_signal(sym, side, strat.name, INTERVAL_SECONDS[tf] * 4):
                sig["id"] = self.store.signal_add(sig)
            else:
                sig["duplicate"] = True
        return {"symbol": sym, "timeframe": tf, "strategy": strat.name, "signal": sig, "source": src,
                "text": format_signal(sig)}

    async def _score(self, sym: str, side: str, tf: str) -> float:
        try:
            from .scanner import confluence
            tfs = self.s.confluence_timeframes if self.s else ["15m", "1h", "4h"]
            if tf not in tfs:
                tfs = [tf, *tfs]
            c = await confluence(self.data, sym, tfs)
            sc = c["score"] if side == "LONG" else -c["score"]
            return max(0.0, min(100.0, 50 + sc / 2))
        except Exception:  # noqa: BLE001
            return 50.0

    async def scan_strategies(self, symbols: list[str], strategies: list[str] | None = None,
                              timeframe: str | None = None, record: bool = True) -> list[dict]:
        out = []
        for sym in symbols:
            for st in strategies or list(BUILTIN):
                try:
                    r = await self.evaluate(sym, st, timeframe, record=record)
                    if r.get("signal") and not r["signal"].get("duplicate"):
                        out.append(r)
                except Exception:  # noqa: BLE001
                    continue
        return out

    async def track(self) -> list[dict]:
        """Update open signals: TP1/TP2/SL/expired, MFE/MAE. Returns closed/updated events."""
        events = []
        for sig in self.store.signals(status="open", limit=500):
            try:
                ev = await self._track_one(sig)
                if ev:
                    events.append(ev)
            except Exception:  # noqa: BLE001
                continue
        return events

    async def _track_one(self, sig: dict) -> dict | None:
        tf = sig["timeframe"]
        iv = INTERVAL_SECONDS[tf]
        sig_ts = float(sig["ts"])
        meta = sig.get("meta") if isinstance(sig.get("meta"), dict) else {}
        ks, _ = await self.data.klines(sig["symbol"], tf, limit=1000, start=int(sig_ts) - iv)
        # Only bars that OPENED after the signal: the high/low of the bar the signal was issued
        # in happened partly BEFORE the signal and must not count as a TP/SL hit. The rest of
        # that bar is covered with 1m candles that opened after the signal.
        bars = [k for k in ks if k.t >= sig_ts]
        partial = [k for k in ks if k.t < sig_ts < k.t + iv]
        if partial and iv > 60:
            try:
                ms, _ = await self.data.klines(sig["symbol"], "1m", limit=iv // 60 + 2, start=int(sig_ts))
                end = partial[0].t + iv
                bars = [k for k in ms if sig_ts <= k.t < end] + bars
            except Exception:  # noqa: BLE001
                pass
        bars.sort(key=lambda k: k.t)
        if not bars:
            return None
        long_ = sig["side"] == "LONG"
        risk = abs(sig["entry"] - sig["sl"]) or 1e-9
        mfe, mae = sig.get("mfe") or 0.0, sig.get("mae") or 0.0
        hit_tp1 = bool(sig.get("hit_tp1"))
        # Bars are re-read from the start on every tick: the break-even stop only applies to bars
        # AFTER the one that hit TP1 (before this fix an early dip below entry closed the signal
        # as tp1_be as soon as TP1 had been touched later, i.e. almost every signal).
        tp1_t = meta.get("tp1_t")
        if hit_tp1 and tp1_t is None:
            tp1_t = time.time() - 2 * iv  # legacy row: TP1 bar unknown -> judge only recent bars
        for k in bars:
            fav = (k.h - sig["entry"]) if long_ else (sig["entry"] - k.l)
            adv = (sig["entry"] - k.l) if long_ else (k.h - sig["entry"])
            mfe, mae = max(mfe, fav / risk), max(mae, adv / risk)
            be_active = hit_tp1 and tp1_t is not None and k.t > tp1_t
            stop = sig["entry"] if be_active else sig["sl"]
            if hit_tp1 and not be_active:
                # bar is before/at the TP1 bar: the original stop is irrelevant (TP1 came first)
                continue
            if (long_ and k.l <= stop) or (not long_ and k.h >= stop):
                res = 0.5 * abs(sig["tp1"] - sig["entry"]) / risk if be_active else -1.0
                status = "tp1_be" if be_active else "sl"
                self.store.signal_update(sig["id"], status=status, closed_ts=time.time(), exit_price=stop,
                                         result_r=res, mfe=mfe, mae=mae)
                return {**sig, "status": status, "result_r": res}
            if not hit_tp1 and ((long_ and k.h >= sig["tp1"]) or (not long_ and k.l <= sig["tp1"])):
                hit_tp1, tp1_t = True, k.t
                meta = {**meta, "tp1_t": k.t}
                self.store.signal_update(sig["id"], hit_tp1=1, mfe=mfe, mae=mae, meta=json.dumps(meta))
            if hit_tp1 and ((long_ and k.h >= sig["tp2"]) or (not long_ and k.l <= sig["tp2"])):
                res = 0.5 * abs(sig["tp1"] - sig["entry"]) / risk + 0.5 * abs(sig["tp2"] - sig["entry"]) / risk
                self.store.signal_update(sig["id"], status="tp2", closed_ts=time.time(), exit_price=sig["tp2"],
                                         result_r=res, mfe=mfe, mae=mae)
                return {**sig, "status": "tp2", "result_r": res}
        if sig.get("expires") and time.time() > sig["expires"]:
            px = bars[-1].c
            res = ((px - sig["entry"]) if long_ else (sig["entry"] - px)) / risk
            if hit_tp1:
                res = 0.5 * abs(sig["tp1"] - sig["entry"]) / risk + 0.5 * res
            self.store.signal_update(sig["id"], status="expired", closed_ts=time.time(), exit_price=px,
                                     result_r=res, mfe=mfe, mae=mae)
            return {**sig, "status": "expired", "result_r": res}
        self.store.signal_update(sig["id"], mfe=mfe, mae=mae)
        return None

    def stats(self, strategy: str | None = None, days: float = 30) -> dict:
        rows = self.store.q("SELECT * FROM signals WHERE ts>?" + (" AND strategy=?" if strategy else ""),
                            (time.time() - days * 86400, strategy) if strategy else (time.time() - days * 86400,))
        closed = [r for r in rows if r["status"] != "open"]
        by: dict[str, dict] = {}
        for r in closed:
            b = by.setdefault(r["strategy"], {"closed": 0, "wins": 0, "sum_r": 0.0, "tp1_rate": 0})
            b["closed"] += 1
            b["wins"] += 1 if (r["result_r"] or 0) > 0 else 0
            b["sum_r"] += r["result_r"] or 0
            b["tp1_rate"] += 1 if r["hit_tp1"] else 0
        for b in by.values():
            n = b["closed"]
            b["winrate"] = round(b["wins"] / n * 100, 1)
            b["expectancy_r"] = round(b["sum_r"] / n, 2)
            b["tp1_rate"] = round(b["tp1_rate"] / n * 100, 1)
        wins = sum(1 for r in closed if (r["result_r"] or 0) > 0)
        return {"days": days, "total": len(rows), "open": len(rows) - len(closed), "closed": len(closed),
                "winrate": round(wins / len(closed) * 100, 1) if closed else None,
                "expectancy_r": round(sum(r["result_r"] or 0 for r in closed) / len(closed), 2) if closed else None,
                "by_strategy": by}
