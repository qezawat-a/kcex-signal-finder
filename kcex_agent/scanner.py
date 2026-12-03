"""Market scanner over all KCEX USDT-M perpetuals + multi-timeframe confluence.

Stage 1 (one call, all symbols): ticker filters - volume, % change, funding, OI change,
          24h range position, new listings.
Stage 2 (top-N by volume that passed stage 1): kline indicators on the scan timeframe -
          RSI, MACD, EMA cross, Bollinger, Supertrend, VWAP, Ichimoku, ADX, Stoch RSI,
          divergence, ATR/volatility, volume spike, range breakout, liquidation-style moves,
          plus any user DSL condition.
Stage 3 (optional, final candidates): order-book imbalance.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field, asdict
from typing import Any

from .dsl import Rule
from .indicators import Series, last
from .symbols import norm_interval, norm_symbol, parse_intervals

log = logging.getLogger("kcex.scanner")

# name -> (bias, DSL expression, weight). Bias +1 bullish / -1 bearish / 0 neutral.
CONDITIONS: dict[str, tuple[int, str, float]] = {
    "rsi_oversold": (1, "rsi(14) < 30", 10),
    "rsi_overbought": (-1, "rsi(14) > 70", 10),
    "rsi_cross_up_30": (1, "crosses_above(rsi(14), 30)", 12),
    "rsi_cross_down_70": (-1, "crosses_below(rsi(14), 70)", 12),
    "macd_bull_cross": (1, "crosses_above(macd(), macd_signal())", 12),
    "macd_bear_cross": (-1, "crosses_below(macd(), macd_signal())", 12),
    "ema_golden_cross": (1, "crosses_above(ema(9), ema(21))", 12),
    "ema_death_cross": (-1, "crosses_below(ema(9), ema(21))", 12),
    "above_ema200": (1, "close > ema(200)", 4),
    "below_ema200": (-1, "close < ema(200)", 4),
    "bb_upper_break": (1, "close > bb_upper(20, 2)", 8),
    "bb_lower_break": (-1, "close < bb_lower(20, 2)", 8),
    "bb_squeeze": (0, "bb_width(20, 2) <= lowest(bb_width(20, 2), 100) * 1.1", 6),
    "supertrend_bull_flip": (1, "supertrend_dir(10, 3) == 1 and shift(supertrend_dir(10, 3), 1) == -1", 14),
    "supertrend_bear_flip": (-1, "supertrend_dir(10, 3) == -1 and shift(supertrend_dir(10, 3), 1) == 1", 14),
    "vwap_reclaim": (1, "crosses_above(close, vwap())", 8),
    "vwap_loss": (-1, "crosses_below(close, vwap())", 8),
    "ichimoku_bull_break": (1, "close > cloud_top() and shift(close, 1) <= shift(cloud_top(), 1)", 12),
    "ichimoku_bear_break": (-1, "close < cloud_bottom() and shift(close, 1) >= shift(cloud_bottom(), 1)", 12),
    "strong_trend_up": (1, "adx(14) > 25 and plus_di(14) > minus_di(14)", 8),
    "strong_trend_down": (-1, "adx(14) > 25 and minus_di(14) > plus_di(14)", 8),
    "stochrsi_bull_cross": (1, "crosses_above(stochrsi_k(), stochrsi_d()) and stochrsi_k() < 25", 10),
    "stochrsi_bear_cross": (-1, "crosses_below(stochrsi_k(), stochrsi_d()) and stochrsi_k() > 75", 10),
    "rsi_bull_divergence": (1, "rsi_div() == 1 or shift(rsi_div(), 1) == 1 or shift(rsi_div(), 2) == 1", 14),
    "rsi_bear_divergence": (-1, "rsi_div() == -1 or shift(rsi_div(), 1) == -1 or shift(rsi_div(), 2) == -1", 14),
    "range_breakout_up": (1, "close > donchian_high(20)", 12),
    "range_breakout_down": (-1, "close < donchian_low(20)", 12),
    "volume_spike": (0, "volume > 3 * vol_sma(20)", 10),
    "high_volatility": (0, "atr_pct(14) > 1.5 * shift(atr_pct(14), 20) and atr_pct(14) > 1", 4),
    # liquidation-style move: candle range > 3 ATR on > 3x volume (cascade / squeeze)
    "liquidation_dump": (-1, "(high - low) > 3 * shift(atr(14), 1) and close < open and volume > 3 * vol_sma(20)", 16),
    "liquidation_squeeze": (1, "(high - low) > 3 * shift(atr(14), 1) and close > open and volume > 3 * vol_sma(20)", 16),
}
_COMPILED: dict[str, Rule] = {}


def _rule(name_or_expr: str) -> Rule:
    if name_or_expr not in _COMPILED:
        expr = CONDITIONS[name_or_expr][1] if name_or_expr in CONDITIONS else name_or_expr
        _COMPILED[name_or_expr] = Rule(expr)
    return _COMPILED[name_or_expr]


PRESETS: dict[str, dict] = {
    "top_movers": {"sort_by": "abs_change", "kline_checks": False, "top": 15},
    "gainers": {"sort_by": "change", "kline_checks": False, "top": 15},
    "losers": {"sort_by": "-change", "kline_checks": False, "top": 15},
    "volume_leaders": {"sort_by": "volume", "kline_checks": False, "top": 15},
    "funding_extremes": {"funding_abs_min": 0.0005, "sort_by": "abs_funding", "kline_checks": False, "top": 20},
    "oi_surge": {"oi_change_min": 5.0, "sort_by": "oi_change", "kline_checks": False, "top": 20},
    "near_24h_high": {"range_pos_min": 0.97, "sort_by": "volume", "kline_checks": False, "top": 20},
    "near_24h_low": {"range_pos_max": 0.03, "sort_by": "volume", "kline_checks": False, "top": 20},
    "new_listings": {"new_only": True, "kline_checks": False, "top": 30},
    "volume_spike": {"require_any": ["volume_spike"], "top": 15},
    "breakouts": {"require_any": ["range_breakout_up", "range_breakout_down", "bb_upper_break", "bb_lower_break"], "top": 15},
    "oversold": {"require_any": ["rsi_oversold", "rsi_cross_up_30", "stochrsi_bull_cross"], "top": 15},
    "overbought": {"require_any": ["rsi_overbought", "rsi_cross_down_70", "stochrsi_bear_cross"], "top": 15},
    "trend_flips": {"require_any": ["supertrend_bull_flip", "supertrend_bear_flip", "ema_golden_cross", "ema_death_cross"], "top": 15},
    "divergences": {"require_any": ["rsi_bull_divergence", "rsi_bear_divergence"], "top": 15},
    "liquidation_moves": {"require_any": ["liquidation_dump", "liquidation_squeeze"], "top": 15},
    "volatile": {"min_atr_pct": 1.5, "top": 15, "sort_by": "atr_pct"},
    "best_setups": {"min_score": 30, "top": 10},
    # research presets (see STRATEGY_RESULTS.md): a hit = the strategy triggered on the last CLOSED bar
    "best_signals": {"strategy": ["best_bb_squeeze_st_1h", "best_supertrend_adx_4h", "best_supertrend_daily_4h"], "top": 20},
    "best_bb_squeeze_st_1h": {"strategy": "best_bb_squeeze_st_1h", "top": 20},
    "best_supertrend_adx_4h": {"strategy": "best_supertrend_adx_4h", "top": 20},
    "best_supertrend_daily_4h": {"strategy": "best_supertrend_daily_4h", "top": 20},
}


@dataclass
class ScanHit:
    symbol: str
    score: float
    bias: str
    last: float
    change_pct: float
    volume_usdt: float
    funding_rate: float | None
    tags: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    source: str = "kcex"

    def to_dict(self) -> dict:
        return asdict(self)

    def line(self) -> str:
        fr = f" fund {self.funding_rate * 100:+.3f}%" if self.funding_rate is not None else ""
        src = "" if self.source == "kcex" else f" [FALLBACK:{self.source}]"
        lv = ""
        for sg in self.metrics.get("strategy_signals") or []:
            lv += (f"\n   ↳ {sg['strategy']} {sg['timeframe']} {sg['side']} entry {sg['entry']:g} SL {sg['sl']:g} "
                   f"TP1 {sg['tp1']:g} TP2 {sg['tp2']:g}")
        return (f"{self.symbol} {self.last:g} ({self.change_pct:+.2f}%) vol ${self.volume_usdt / 1e6:.1f}M{fr} "
                f"score {self.score:.0f} {self.bias} {' '.join(self.tags[:6])}{src}{lv}")


class Scanner:
    def __init__(self, data, store=None, settings=None):
        self.data = data
        self.store = store
        self.s = settings
        self.sem = asyncio.Semaphore(8)

    async def scan(self, params: dict | None = None, preset: str | None = None) -> dict:
        p = dict(PRESETS.get(preset or "", {}))
        p.update(params or {})
        t0 = time.time()
        tf = parse_intervals(p.get("timeframe") or (self.s.scan_timeframe if self.s else "15m"))[0]
        tickers = await self.data.tickers()
        min_vol = float(p.get("min_volume", self.s.min_volume_usdt if self.s else 1e6))
        universe = p.get("symbols")
        if not universe and self.store is not None:
            # "Scan only these coins" (runtime setting scan_only, /only BTC ETH): every scan without an
            # explicit symbol list - auto-scan, presets, scan alarms, AI agent - is limited to them.
            only = self.store.get("rt:scan_only", None)
            if only:
                universe = list(only)
                p.setdefault("min_volume", 0)
        if isinstance(universe, str) and self.store is not None and not any(c in universe for c in ",_"):
            universe = self.store.watchlist(universe)
        if universe:
            want = {norm_symbol(x) for x in (universe if isinstance(universe, list) else universe.split(","))}
            tickers = [t for t in tickers if t.symbol in want]
            min_vol = float(p.get("min_volume", 0))
        new_syms: set[str] = set()
        if self.store is not None:
            new_syms = set(self.store.mark_seen([t.symbol for t in tickers]))
            try:
                listed = await self._new_from_contracts()
                new_syms |= listed
            except Exception:  # noqa: BLE001
                pass
        hits: list[ScanHit] = []
        for t in tickers:
            if t.volume_usdt < min_vol and not (p.get("new_only") and t.symbol in new_syms):
                continue
            if "min_change" in p and t.change_pct < float(p["min_change"]):
                continue
            if "max_change" in p and t.change_pct > float(p["max_change"]):
                continue
            if "min_abs_change" in p and abs(t.change_pct) < float(p["min_abs_change"]):
                continue
            fr = t.funding_rate
            if "funding_abs_min" in p and (fr is None or abs(fr) < float(p["funding_abs_min"])):
                continue
            if "min_funding" in p and (fr is None or fr < float(p["min_funding"])):
                continue
            if "max_funding" in p and (fr is None or fr > float(p["max_funding"])):
                continue
            rng = (t.high24 - t.low24)
            pos = (t.last - t.low24) / rng if rng > 0 else 0.5
            if "range_pos_min" in p and pos < float(p["range_pos_min"]):
                continue
            if "range_pos_max" in p and pos > float(p["range_pos_max"]):
                continue
            if p.get("new_only") and t.symbol not in new_syms:
                continue
            oi_ch = self.store.oi_change(t.symbol, float(p.get("oi_window", 3600))) if self.store is not None else None
            if "oi_change_min" in p and (oi_ch is None or abs(oi_ch) < float(p["oi_change_min"])):
                continue
            tags, score = [], 0.0
            if t.symbol in new_syms:
                tags.append("new_listing")
                score += 10
            if fr is not None and abs(fr) >= 0.0005:
                tags.append("funding_extreme_pos" if fr > 0 else "funding_extreme_neg")
                score += 8
            if oi_ch is not None and abs(oi_ch) >= 5:
                tags.append(f"oi_{'up' if oi_ch > 0 else 'down'}_{abs(oi_ch):.0f}%")
                score += 8
            if pos >= 0.97:
                tags.append("near_24h_high")
            elif pos <= 0.03:
                tags.append("near_24h_low")
            hits.append(ScanHit(symbol=t.symbol, score=score, bias="NEUTRAL", last=t.last, change_pct=t.change_pct,
                                volume_usdt=t.volume_usdt, funding_rate=fr, tags=tags,
                                metrics={"range_pos_24h": round(pos, 3), "oi_change_pct": oi_ch,
                                         "open_interest_usdt": t.open_interest_usdt, "spread_pct":
                                         round((t.ask - t.bid) / t.last * 100, 4) if t.ask and t.bid and t.last else None},
                                source=t.source))
        strat_names = p.get("strategy") or p.get("strategies")
        if strat_names:
            return await self._scan_strategies(p, strat_names, hits, universe, tickers, t0, preset)
        kline_checks = p.get("kline_checks", True) and not p.get("new_only")
        expr = p.get("condition")
        require_any = p.get("require_any") or []
        require_all = p.get("require_all") or []
        if isinstance(require_any, str):
            require_any = [x.strip() for x in require_any.split(",") if x.strip()]
        if isinstance(require_all, str):
            require_all = [x.strip() for x in require_all.split(",") if x.strip()]
        if expr:
            _rule(expr)  # validate early
        if kline_checks:
            hits.sort(key=lambda h: h.volume_usdt, reverse=True)
            top_n = int(p.get("top_n", self.s.scan_top_n if self.s else 60))
            cand = hits[:top_n] if not universe else hits
            await asyncio.gather(*(self._enrich(h, tf, expr, int(p.get("limit", 300))) for h in cand))
            hits = cand
            if expr:
                hits = [h for h in hits if h.metrics.get("condition")]
            if require_any:
                hits = [h for h in hits if any(r in h.tags for r in require_any)]
            if require_all:
                hits = [h for h in hits if all(r in h.tags for r in require_all)]
            if "min_atr_pct" in p:
                hits = [h for h in hits if (h.metrics.get("atr_pct") or 0) >= float(p["min_atr_pct"])]
            if "min_vol_spike" in p:
                hits = [h for h in hits if (h.metrics.get("vol_spike") or 0) >= float(p["min_vol_spike"])]
            if "rsi_below" in p:
                hits = [h for h in hits if h.metrics.get("rsi") is not None and h.metrics["rsi"] < float(p["rsi_below"])]
            if "rsi_above" in p:
                hits = [h for h in hits if h.metrics.get("rsi") is not None and h.metrics["rsi"] > float(p["rsi_above"])]
            if "min_score" in p:
                hits = [h for h in hits if h.score >= float(p["min_score"])]
        if p.get("include_depth"):
            await asyncio.gather(*(self._depth(h) for h in hits[: int(p.get("top", 15))]))
            if "min_imbalance" in p:
                hits = [h for h in hits if abs(h.metrics.get("book_imbalance") or 0) >= float(p["min_imbalance"])]
        sort_by = p.get("sort_by", "score")
        keyf = {
            "score": lambda h: h.score, "volume": lambda h: h.volume_usdt, "change": lambda h: h.change_pct,
            "-change": lambda h: -h.change_pct, "abs_change": lambda h: abs(h.change_pct),
            "abs_funding": lambda h: abs(h.funding_rate or 0), "funding": lambda h: h.funding_rate or 0,
            "oi_change": lambda h: abs(h.metrics.get("oi_change_pct") or 0),
            "atr_pct": lambda h: h.metrics.get("atr_pct") or 0, "vol_spike": lambda h: h.metrics.get("vol_spike") or 0,
        }.get(sort_by, lambda h: h.score)
        hits.sort(key=keyf, reverse=True)
        top = int(p.get("top", 20))
        src = hits[0].source if hits else (tickers[0].source if tickers else "none")
        return {"preset": preset, "timeframe": tf, "count": len(hits), "universe": len(tickers),
                "source": src, "fallback": not str(src).startswith("kcex"), "elapsed_s": round(time.time() - t0, 2),
                "hits": [h.to_dict() for h in hits[:top]], "_objs": hits[:top]}

    async def _scan_strategies(self, p: dict, names, hits: list[ScanHit], universe, tickers, t0: float,
                               preset: str | None) -> dict:
        """Strategy scan: hit = a strategy (e.g. a best_* preset) triggered on the last closed bar."""
        from .strategies import get_strategy
        from .symbols import INTERVAL_SECONDS
        if isinstance(names, str):
            names = [x.strip() for x in names.split(",") if x.strip()]
        strats = [get_strategy(n, self.store) for n in names]
        tf_override = p.get("timeframe")
        hits.sort(key=lambda h: h.volume_usdt, reverse=True)
        top_n = int(p.get("top_n", self.s.scan_top_n if self.s else 60))
        cand = hits[:top_n] if not universe else hits

        async def check(h: ScanHit) -> None:
            by_tf: dict[str, list] = {}
            for st in strats:
                by_tf.setdefault(norm_interval(tf_override or st.timeframe), []).append(st)
            for tf, group in by_tf.items():
                need = max(st.lookback(INTERVAL_SECONDS[tf]) for st in group)
                async with self.sem:
                    try:
                        ks, src = await self.data.klines(h.symbol, tf, limit=need)
                    except Exception as e:  # noqa: BLE001
                        h.metrics["error"] = str(e)[:120]
                        continue
                if len(ks) < 30:
                    continue
                if src != "kcex" and h.source == "kcex":
                    h.metrics["kline_source"] = src
                s = Series(ks)
                i = len(s) - 2  # last closed bar (no repainting)
                for st in group:
                    try:
                        side = st.signal_at(s, i)
                    except Exception:  # noqa: BLE001
                        side = None
                    if not side:
                        continue
                    lv = st.levels(s, i, side)
                    h.tags.append(f"{st.name}_{side.lower()}")
                    h.metrics.setdefault("strategy_signals", []).append(
                        {"strategy": st.name, "timeframe": tf, "side": side, "bar_time": s.t[i], "entry": lv["entry"],
                         "sl": lv["sl"], "tp1": lv["tp1"], "tp2": lv["tp2"], "rr": lv["rr"],
                         "oos_pf": (st.research or {}).get("oos_pf")})
                    h.score += 50 + 20 * max(0.0, float((st.research or {}).get("oos_pf") or 1.0) - 1.0)
                    h.bias = side if h.bias in ("NEUTRAL", side) else "MIXED"

        await asyncio.gather(*(check(h) for h in cand))
        hits = [h for h in cand if h.metrics.get("strategy_signals")]
        hits.sort(key=lambda h: (h.score, h.volume_usdt), reverse=True)
        top = int(p.get("top", 20))
        src = hits[0].source if hits else (tickers[0].source if tickers else "none")
        tfs = sorted({norm_interval(tf_override or st.timeframe) for st in strats})
        return {"preset": preset, "timeframe": ",".join(tfs), "strategies": [st.name for st in strats],
                "count": len(hits), "universe": len(tickers), "source": src,
                "fallback": not str(src).startswith("kcex"), "elapsed_s": round(time.time() - t0, 2),
                "hits": [h.to_dict() for h in hits[:top]], "_objs": hits[:top]}

    async def _new_from_contracts(self) -> set[str]:
        cs = await self.data.contracts()
        now = time.time() * 1000
        return {c.symbol for c in cs if c.symbol.endswith("_USDT") and not c.hidden and c.state == 0 and
                (c.is_new or (c.created_ms and now - c.created_ms < 3 * 86400_000))}

    async def _enrich(self, h: ScanHit, tf: str, expr: str | None, limit: int) -> None:
        async with self.sem:
            try:
                ks, src = await self.data.klines(h.symbol, tf, limit=limit)
            except Exception as e:  # noqa: BLE001
                h.metrics["error"] = str(e)[:120]
                return
        if len(ks) < 30:
            return
        s = Series(ks)
        i = len(s) - 1
        evaluate_series(h, s, i)
        if src != "kcex" and h.source == "kcex":
            h.metrics["kline_source"] = src
        if expr:
            h.metrics["condition"] = bool(_rule(expr).at(s, i))

    async def _depth(self, h: ScanHit) -> None:
        try:
            d = await self.data.depth(h.symbol, 50)
            imb = d.imbalance(20)
            h.metrics["book_imbalance"] = round(imb, 3)
            if imb > 0.3:
                h.tags.append("bid_wall")
                h.score += 5
            elif imb < -0.3:
                h.tags.append("ask_wall")
                h.score += 5
        except Exception as e:  # noqa: BLE001
            h.metrics["depth_error"] = str(e)[:80]


def evaluate_series(h: ScanHit, s: Series, i: int) -> None:
    bull = bear = 0.0
    for name, (bias, _expr, w) in CONDITIONS.items():
        try:
            ok = _rule(name).at(s, i)
        except Exception:  # noqa: BLE001
            ok = False
        if ok:
            h.tags.append(name)
            if bias > 0:
                bull += w
            elif bias < 0:
                bear += w
            else:
                bull += w / 2
                bear += w / 2
    r = s.get("rsi", 14)[i]
    a = s.get("atr", 14)[i]
    vs = s.get("volsma", 20)[i]
    adx_v = s.get("adx", 14)[0][i]
    h.metrics.update({
        "rsi": round(r, 2) if r is not None else None,
        "atr_pct": round(a / s.c[i] * 100, 3) if a else None,
        "vol_spike": round(s.v[i] / vs, 2) if vs else None,
        "adx": round(adx_v, 1) if adx_v is not None else None,
        "supertrend_dir": s.get("supertrend", 10, 3.0)[1][i],
        "ema200_dist_pct": round((s.c[i] / last(s.get("ema", 200)) - 1) * 100, 2) if last(s.get("ema", 200)) else None,
    })
    # funding contrarian bonus
    if h.funding_rate is not None:
        if h.funding_rate >= 0.0005:
            bear += 4
        elif h.funding_rate <= -0.0005:
            bull += 4
    diff = bull - bear
    h.bias = "LONG" if diff > 5 else "SHORT" if diff < -5 else "NEUTRAL"
    h.score += max(bull, bear) + abs(diff) * 0.5


async def confluence(data, symbol: str, timeframes: list[str] | None = None) -> dict:
    """Multi-timeframe confluence: run every condition on each timeframe and combine
    into a -100..+100 score (positive = bullish), weighting higher timeframes more."""
    tfs = [norm_interval(t) for t in (timeframes or ["15m", "1h", "4h"])]
    weights = {"1m": 0.5, "5m": 0.7, "15m": 1.0, "30m": 1.1, "1h": 1.3, "4h": 1.6, "8h": 1.7, "1d": 2.0, "1w": 2.2, "1M": 2.4}
    per: dict[str, Any] = {}
    total = wsum = 0.0
    source = ""

    async def one(tf: str):
        ks, src = await data.klines(symbol, tf, limit=300)
        return tf, ks, src

    results = await asyncio.gather(*(one(tf) for tf in tfs), return_exceptions=True)
    for r in results:
        if isinstance(r, Exception):
            continue
        tf, ks, src = r
        source = source or src
        if len(ks) < 30:
            continue
        s = Series(ks)
        i = len(s) - 1
        bull = bear = 0.0
        tags = []
        for name, (bias, _e, w) in CONDITIONS.items():
            if bias == 0:
                continue
            try:
                if _rule(name).at(s, i):
                    tags.append(name)
                    bull += w if bias > 0 else 0
                    bear += w if bias < 0 else 0
            except Exception:  # noqa: BLE001
                pass
        # persistent state components (not just events)
        c = s.c[i]
        e50, e200 = s.get("ema", 50)[i], s.get("ema", 200)[i]
        st = s.get("supertrend", 10, 3.0)[1][i]
        rr = s.get("rsi", 14)[i] or 50
        macd_h = s.get("macd", 12, 26, 9)[2][i] or 0
        state = 0.0
        state += 10 if e50 and c > e50 else -10
        state += 10 if e200 and c > e200 else -10 if e200 else 0
        state += 10 if st == 1 else -10
        state += 8 if macd_h > 0 else -8
        state += (rr - 50) / 2.5
        raw = max(-100.0, min(100.0, state + (bull - bear)))
        per[tf] = {"score": round(raw, 1), "tags": tags, "rsi": round(rr, 1), "supertrend": st,
                   "close": c, "source": src}
        total += raw * weights.get(tf, 1)
        wsum += weights.get(tf, 1)
    score = total / wsum if wsum else 0.0
    agree = sum(1 for v in per.values() if (v["score"] > 0) == (score > 0)) if per else 0
    verdict = ("STRONG LONG" if score >= 45 else "LONG" if score >= 20 else "STRONG SHORT" if score <= -45
               else "SHORT" if score <= -20 else "NEUTRAL")
    return {"symbol": norm_symbol(symbol), "score": round(score, 1), "verdict": verdict,
            "aligned": f"{agree}/{len(per)}", "timeframes": per, "source": source,
            "fallback": bool(source) and source != "kcex"}
