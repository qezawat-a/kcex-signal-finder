"""Strategy engine: built-in strategies + user rules (DSL/JSON), suggested levels.

A strategy definition (JSON) looks like::

    {"name": "my_rsi", "timeframe": "15m",
     "long":  "crosses_above(rsi(14), 30) and close > ema(200)",
     "short": "crosses_below(rsi(14), 70) and close < ema(200)",
     "sl_atr": 1.5, "tp_atr": [1.5, 3.0], "max_bars": 48,
     "description": "RSI reversal with trend filter"}

Signals are informational only - nothing is ever traded.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .dsl import DSLError, Rule, normalize_condition
from .indicators import Series

BUILTIN: dict[str, dict] = {
    "ema_cross": {"description": "EMA 9/21 cross in the direction of EMA 200",
                  "long": "crosses_above(ema(9), ema(21)) and close > ema(200)",
                  "short": "crosses_below(ema(9), ema(21)) and close < ema(200)"},
    "rsi_reversal": {"description": "RSI leaves oversold/overbought",
                     "long": "crosses_above(rsi(14), 30)", "short": "crosses_below(rsi(14), 70)"},
    "macd_trend": {"description": "MACD line crosses signal with trend (EMA50) and ADX>20",
                   "long": "crosses_above(macd(), macd_signal()) and close > ema(50) and adx(14) > 20",
                   "short": "crosses_below(macd(), macd_signal()) and close < ema(50) and adx(14) > 20"},
    "bb_breakout": {"description": "Close outside Bollinger band after a squeeze, with volume",
                    "long": "close > bb_upper(20, 2) and shift(bb_width(20, 2), 1) < 1.2 * lowest(bb_width(20, 2), 50) + 0.5 and volume > 1.5 * vol_sma(20)",
                    "short": "close < bb_lower(20, 2) and shift(bb_width(20, 2), 1) < 1.2 * lowest(bb_width(20, 2), 50) + 0.5 and volume > 1.5 * vol_sma(20)"},
    "supertrend_flip": {"description": "Supertrend(10,3) direction flip",
                        "long": "supertrend_dir(10, 3) == 1 and shift(supertrend_dir(10, 3), 1) == -1",
                        "short": "supertrend_dir(10, 3) == -1 and shift(supertrend_dir(10, 3), 1) == 1"},
    "donchian_breakout": {"description": "20-bar range breakout on 1.5x volume",
                          "long": "close > donchian_high(20) and volume > 1.5 * vol_sma(20)",
                          "short": "close < donchian_low(20) and volume > 1.5 * vol_sma(20)"},
    "vwap_reclaim": {"description": "Price reclaims / loses session VWAP with momentum",
                     "long": "crosses_above(close, vwap()) and rsi(14) > 50",
                     "short": "crosses_below(close, vwap()) and rsi(14) < 50"},
    "ichimoku_breakout": {"description": "Close breaks the Ichimoku cloud with TK alignment",
                          "long": "close > cloud_top() and shift(close, 1) <= shift(cloud_top(), 1) and tenkan() > kijun()",
                          "short": "close < cloud_bottom() and shift(close, 1) >= shift(cloud_bottom(), 1) and tenkan() < kijun()"},
    "stochrsi_bounce": {"description": "Stoch RSI K/D cross in extreme zone with EMA200 trend",
                        "long": "crosses_above(stochrsi_k(), stochrsi_d()) and stochrsi_k() < 25 and close > ema(200)",
                        "short": "crosses_below(stochrsi_k(), stochrsi_d()) and stochrsi_k() > 75 and close < ema(200)"},
    "rsi_divergence": {"description": "Regular RSI divergence at a swing",
                       "long": "rsi_div() == 1 and rsi(14) < 45", "short": "rsi_div() == -1 and rsi(14) > 55"},
}


# ---------------------------------------------------------------------------------------------
# Research presets (2026-12-03). Chosen by a grid search over ~17k configs per timeframe on
# 10 KCEX USDT perps (BTC ETH SOL XRP BNB DOGE ZEC HYPE SUI LINK), exits/filters picked on the
# first 70% of history, reported on the held-out last 30%, fees 0.03%/side, then re-checked on
# 8 symbols never used in the search (ADA AVAX LTC DOT TRX BCH NEAR APT). See STRATEGY_RESULTS.md.
# Past results are no promise: edges are small (OOS PF 1.3-1.5) and trade counts modest.
# ---------------------------------------------------------------------------------------------
_BB = BUILTIN["bb_breakout"]
BEST: dict[str, dict] = {
    "best_bb_squeeze_st_1h": {
        "description": "1h Bollinger squeeze breakout on 1.5x volume, only in the direction of the 4h Supertrend(10,3). "
                       "SL 2 ATR, 50% off at 3 ATR then stop to break-even, rest at 6 ATR.",
        "timeframe": "1h", "long": _BB["long"], "short": _BB["short"],
        "htf": "4h", "htf_long": "supertrend_dir(10, 3) == 1", "htf_short": "supertrend_dir(10, 3) == -1",
        "sl_atr": 2.0, "tp_atr": [3.0, 6.0], "max_bars": 96, "mode": "partial",
        "research": {"oos_pf": 1.27, "oos_winrate": 51.8, "oos_expectancy_r": 0.137, "oos_trades": 394,
                     "oos_max_dd_r": 13.9, "oos_period": "2026-04-28..2026-12-03", "unseen_symbols_oos_pf": 1.21},
    },
    "best_supertrend_adx_4h": {
        "description": "4h Supertrend(14,4) flip with EMA200 trend and ADX(14)>20. SL 2 ATR, TP 3 ATR (full exit).",
        "timeframe": "4h",
        "long": "supertrend_dir(14, 4) == 1 and shift(supertrend_dir(14, 4), 1) == -1 and close > ema(200) and adx(14) > 20",
        "short": "supertrend_dir(14, 4) == -1 and shift(supertrend_dir(14, 4), 1) == 1 and close < ema(200) and adx(14) > 20",
        "sl_atr": 2.0, "tp_atr": [3.0, 6.0], "max_bars": 96, "mode": "tp1",
        "research": {"oos_pf": 1.52, "oos_winrate": 52.2, "oos_expectancy_r": 0.255, "oos_trades": 90,
                     "oos_max_dd_r": 9.2, "oos_period": "2026-01-08..2026-12-03", "unseen_symbols_oos_pf": 1.06},
    },
    "best_supertrend_daily_4h": {
        "description": "4h Supertrend(10,3) flip on 1.5x volume, only in the direction of the daily close vs EMA50. "
                       "SL 1.5 ATR, TP 1 ATR (full exit) - high win rate, small wins.",
        "timeframe": "4h",
        "long": "supertrend_dir(10, 3) == 1 and shift(supertrend_dir(10, 3), 1) == -1 and volume > 1.5 * vol_sma(20)",
        "short": "supertrend_dir(10, 3) == -1 and shift(supertrend_dir(10, 3), 1) == 1 and volume > 1.5 * vol_sma(20)",
        "htf": "1d", "htf_long": "close > ema(50)", "htf_short": "close < ema(50)",
        "sl_atr": 1.5, "tp_atr": [1.0, 2.0], "max_bars": 48, "mode": "tp1",
        "research": {"oos_pf": 1.33, "oos_winrate": 69.7, "oos_expectancy_r": 0.103, "oos_trades": 66,
                     "oos_max_dd_r": 6.3, "oos_period": "2026-01-08..2026-12-03", "unseen_symbols_oos_pf": 1.80},
    },
}
BUILTIN.update(BEST)
BEST_NAMES = list(BEST)


@dataclass
class Strategy:
    name: str
    long: str = ""
    short: str = ""
    timeframe: str = "15m"
    sl_atr: float = 1.5
    tp_atr: list[float] = field(default_factory=lambda: [1.5, 3.0])
    max_bars: int = 48
    description: str = ""
    # optional higher-timeframe filter: a LONG needs htf_long true on the last CLOSED htf bar
    htf: str = ""
    htf_long: str = ""
    htf_short: str = ""
    mode: str = "tp1"           # preferred backtest/exit mode: tp1 | partial
    research: dict = field(default_factory=dict)  # out-of-sample stats for research presets

    def __post_init__(self):
        self._long = Rule(self.long) if self.long else None
        self._short = Rule(self.short) if self.short else None
        if not self._long and not self._short:
            raise DSLError("strategy needs a long and/or short condition")
        self._htf_long = Rule(self.htf_long) if self.htf_long else None
        self._htf_short = Rule(self.htf_short) if self.htf_short else None
        if self.htf:
            from .symbols import INTERVAL_SECONDS, norm_interval
            self.htf = norm_interval(self.htf)
            self._htf_secs = INTERVAL_SECONDS[self.htf]
        elif self._htf_long or self._htf_short:
            raise DSLError("htf_long/htf_short need htf (e.g. htf='4h')")

    @classmethod
    def from_dict(cls, d: dict, name: str | None = None) -> "Strategy":
        tp = d.get("tp_atr", [1.5, 3.0])
        if isinstance(tp, (int, float)):
            tp = [float(tp), float(tp) * 2]
        return cls(name=name or d.get("name") or "custom",
                   long=normalize_condition(d.get("long") or d.get("buy") or ""),
                   short=normalize_condition(d.get("short") or d.get("sell") or ""),
                   timeframe=d.get("timeframe", "15m"), sl_atr=float(d.get("sl_atr", 1.5)),
                   tp_atr=[float(x) for x in tp], max_bars=int(d.get("max_bars", 48)),
                   description=d.get("description", ""), htf=d.get("htf", "") or "",
                   htf_long=normalize_condition(d.get("htf_long") or ""),
                   htf_short=normalize_condition(d.get("htf_short") or ""),
                   mode=d.get("mode", "tp1") or "tp1", research=dict(d.get("research") or {}))

    def to_dict(self) -> dict:
        d = {"name": self.name, "long": self.long, "short": self.short, "timeframe": self.timeframe,
             "sl_atr": self.sl_atr, "tp_atr": self.tp_atr, "max_bars": self.max_bars, "description": self.description}
        if self.htf:
            d.update(htf=self.htf, htf_long=self.htf_long, htf_short=self.htf_short)
        if self.mode != "tp1":
            d["mode"] = self.mode
        if self.research:
            d["research"] = self.research
        return d

    def warmup(self) -> int:
        return max(r.warmup() for r in (self._long, self._short) if r) + 1

    def lookback(self, bar_seconds: int) -> int:
        """Bars of history a live evaluation needs (rule warm-up + higher-timeframe warm-up)."""
        n = self.warmup() + 50
        if self.htf and bar_seconds:
            hw = max([r.warmup() for r in (self._htf_long, self._htf_short) if r] + [1]) + 5
            n = max(n, hw * max(1, self._htf_secs // bar_seconds) + 50)
        return max(300, n)

    def _htf_ok(self, s: Series, i: int, side: str) -> bool:
        rule = self._htf_long if side == "LONG" else self._htf_short
        if not self.htf or rule is None:
            return True
        hs, idx = s.htf(self._htf_secs)
        j = idx[i] if 0 <= i < len(idx) else -1
        return j >= 0 and bool(rule.series(hs)[j])

    def signal_at(self, s: Series, i: int) -> str | None:
        if self._long and self._long.at(s, i) and self._htf_ok(s, i, "LONG"):
            return "LONG"
        if self._short and self._short.at(s, i) and self._htf_ok(s, i, "SHORT"):
            return "SHORT"
        return None

    def signals(self, s: Series) -> list[str | None]:
        """Signal for every bar at once (identical to ``signal_at``; used by the backtester)."""
        n = len(s)
        lo = self._long.series(s) if self._long else [False] * n
        sh = self._short.series(s) if self._short else [False] * n
        hl = hsh = None
        if self.htf:
            hs, idx = s.htf(self._htf_secs)
            if self._htf_long:
                v = self._htf_long.series(hs)
                hl = [j >= 0 and bool(v[j]) for j in idx]
            if self._htf_short:
                v = self._htf_short.series(hs)
                hsh = [j >= 0 and bool(v[j]) for j in idx]
        out: list[str | None] = []
        for i in range(n):
            if lo[i] and (hl is None or hl[i]):
                out.append("LONG")
            elif sh[i] and (hsh is None or hsh[i]):
                out.append("SHORT")
            else:
                out.append(None)
        return out

    def levels(self, s: Series, i: int, side: str) -> dict:
        return suggest_levels(s, i, side, self.sl_atr, self.tp_atr)


def suggest_levels(s: Series, i: int, side: str, sl_atr: float = 1.5, tp_atr: list[float] | None = None) -> dict:
    """ATR-based entry/SL/TP (+ structure check against the recent swing)."""
    tp_atr = tp_atr or [1.5, 3.0]
    atr_v = s.get("atr", 14)[i] or (s.h[i] - s.l[i]) or s.c[i] * 0.01
    entry = s.c[i]
    lb = max(0, i - 10)
    if side == "LONG":
        swing = min(s.l[lb: i + 1])
        sl = min(entry - sl_atr * atr_v, swing - 0.1 * atr_v) if entry - swing < 3 * atr_v else entry - sl_atr * atr_v
        tps = [entry + t * atr_v for t in tp_atr]
    else:
        swing = max(s.h[lb: i + 1])
        sl = max(entry + sl_atr * atr_v, swing + 0.1 * atr_v) if swing - entry < 3 * atr_v else entry + sl_atr * atr_v
        tps = [entry - t * atr_v for t in tp_atr]
    risk = abs(entry - sl) or atr_v
    rr = abs(tps[0] - entry) / risk
    return {"entry": entry, "sl": sl, "tp1": tps[0], "tp2": tps[1] if len(tps) > 1 else tps[0],
            "rr": round(rr, 2), "atr": atr_v}


def get_strategy(name_or_def: Any, store=None) -> Strategy:
    if isinstance(name_or_def, Strategy):
        return name_or_def
    if isinstance(name_or_def, dict):
        return Strategy.from_dict(name_or_def)
    name = str(name_or_def).strip()
    if name in BUILTIN:
        return Strategy.from_dict(BUILTIN[name], name)
    if store is not None:
        row = store.strategy_get(name)
        if row:
            return Strategy.from_dict(row["rule"], name)
    # a raw expression -> long-only rule
    if any(ch in name for ch in "<>(=") :
        return Strategy(name="adhoc", long=name)
    raise DSLError(f"unknown strategy {name!r}; built-ins: {', '.join(BUILTIN)}")


def list_strategies(store=None) -> list[dict]:
    out = [{"name": k, "builtin": True, **v} for k, v in BUILTIN.items()]
    if store is not None:
        out += [{"name": r["name"], "builtin": False, **r["rule"]} for r in store.strategies()]
    return out
