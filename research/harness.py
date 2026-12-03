"""Research harness: grid backtests of KCEX strategies with in-sample / out-of-sample split.

Uses the product's own DSL (Rule.series), indicators, Series.htf and the same trade model as
kcex_agent.backtest.run_backtest (verified equal in check_sim.py), but with a fast simulator so
that tens of thousands of configs x symbols can be run.
"""
from __future__ import annotations

import json
import math
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from kcex_agent.dsl import Rule  # noqa: E402
from kcex_agent.indicators import Series  # noqa: E402
from kcex_agent.strategies import BUILTIN  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SYMBOLS = ["BTC", "ETH", "SOL", "XRP", "BNB", "DOGE", "ZEC", "HYPE", "SUI", "LINK"]
TFS = ["15m", "1h", "4h"]
HTF = {"15m": 3600, "1h": 14400, "4h": 86400}
HTF_NAME = {"15m": "1h", "1h": "4h", "4h": "1d"}
FEE_PCT = 0.03          # per side on notional: KCEX taker 0.01% + ~0.02% slippage allowance
SPLIT = 0.70
START = 300             # warm-up bars skipped (>= any rule warm-up incl. ema(200))

ENTRIES: dict[str, tuple[str, str]] = {
    "ema_9_21": ("crosses_above(ema(9), ema(21))", "crosses_below(ema(9), ema(21))"),
    "ema_20_50": ("crosses_above(ema(20), ema(50))", "crosses_below(ema(20), ema(50))"),
    "ema_50_200": ("crosses_above(ema(50), ema(200))", "crosses_below(ema(50), ema(200))"),
    "rsi_30_70": ("crosses_above(rsi(14), 30)", "crosses_below(rsi(14), 70)"),
    "rsi_25_75": ("crosses_above(rsi(14), 25)", "crosses_below(rsi(14), 75)"),
    "rsi_mom_50": ("crosses_above(rsi(14), 55)", "crosses_below(rsi(14), 45)"),
    "macd_cross": ("crosses_above(macd(), macd_signal())", "crosses_below(macd(), macd_signal())"),
    "macd_zero": ("crosses_above(macd(), 0)", "crosses_below(macd(), 0)"),
    "bb_break": ("crosses_above(close, bb_upper(20, 2))", "crosses_below(close, bb_lower(20, 2))"),
    "bb_revert": ("crosses_above(close, bb_lower(20, 2))", "crosses_below(close, bb_upper(20, 2))"),
    "st_10_3": ("supertrend_dir(10, 3) == 1 and shift(supertrend_dir(10, 3), 1) == -1",
                "supertrend_dir(10, 3) == -1 and shift(supertrend_dir(10, 3), 1) == 1"),
    "st_10_2": ("supertrend_dir(10, 2) == 1 and shift(supertrend_dir(10, 2), 1) == -1",
                "supertrend_dir(10, 2) == -1 and shift(supertrend_dir(10, 2), 1) == 1"),
    "st_14_4": ("supertrend_dir(14, 4) == 1 and shift(supertrend_dir(14, 4), 1) == -1",
                "supertrend_dir(14, 4) == -1 and shift(supertrend_dir(14, 4), 1) == 1"),
    "donch_20": ("crosses_above(close, donchian_high(20))", "crosses_below(close, donchian_low(20))"),
    "donch_55": ("crosses_above(close, donchian_high(55))", "crosses_below(close, donchian_low(55))"),
    "vwap_cross": ("crosses_above(close, vwap()) and rsi(14) > 50", "crosses_below(close, vwap()) and rsi(14) < 50"),
    "ichimoku": tuple(BUILTIN["ichimoku_breakout"][k] for k in ("long", "short")),
    "stochrsi_x": ("crosses_above(stochrsi_k(), stochrsi_d()) and stochrsi_k() < 25",
                   "crosses_below(stochrsi_k(), stochrsi_d()) and stochrsi_k() > 75"),
    "rsi_div": tuple(BUILTIN["rsi_divergence"][k] for k in ("long", "short")),
    "pullback_ema20": ("close > ema(50) and crosses_above(close, ema(20))", "close < ema(50) and crosses_below(close, ema(20))"),
}
for _n, _d in BUILTIN.items():
    if not _n.startswith("best_"):  # the 10 original built-ins only
        ENTRIES["builtin_" + _n] = (_d["long"], _d["short"])

# filters: (long, short) for this timeframe, or ("htf", long, short) on the next timeframe up
FILTERS: dict[str, list] = {
    "none": [],
    "ema200": [("close > ema(200)", "close < ema(200)")],
    "adx20": [("adx(14) > 20", "adx(14) > 20")],
    "adx25": [("adx(14) > 25", "adx(14) > 25")],
    "vol": [("volume > 1.5 * vol_sma(20)", "volume > 1.5 * vol_sma(20)")],
    "htf_ema50": [("htf", "close > ema(50)", "close < ema(50)")],
    "htf_st": [("htf", "supertrend_dir(10, 3) == 1", "supertrend_dir(10, 3) == -1")],
    "ema200+adx20": [("close > ema(200)", "close < ema(200)"), ("adx(14) > 20", "adx(14) > 20")],
    "htf_ema50+adx20": [("htf", "close > ema(50)", "close < ema(50)"), ("adx(14) > 20", "adx(14) > 20")],
    "htf_ema50+vol": [("htf", "close > ema(50)", "close < ema(50)"), ("volume > 1.5 * vol_sma(20)", "volume > 1.5 * vol_sma(20)")],
    "htf_st+adx20": [("htf", "supertrend_dir(10, 3) == 1", "supertrend_dir(10, 3) == -1"), ("adx(14) > 20", "adx(14) > 20")],
    "htf_ema50+ema200": [("htf", "close > ema(50)", "close < ema(50)"), ("close > ema(200)", "close < ema(200)")],
}

EXITS = [(sl, tp, mode, mb) for sl in (1.0, 1.5, 2.0) for tp in ((1.0, 2.0), (1.5, 3.0), (2.0, 4.0), (3.0, 6.0))
         for mode in ("tp1", "partial") for mb in (48, 96)]


def load_series(sym: str, tf: str) -> Series:
    rows = json.load(open(os.path.join(HERE, "data", f"{sym}_{tf}.json")))
    return Series([SimpleNamespace(t=r[0], o=r[1], h=r[2], l=r[3], c=r[4], v=r[5], q=r[6]) for r in rows])


def bool_arrays(s: Series, tf: str, long: str, short: str) -> tuple[list, list]:
    return [bool(x) for x in Rule(long).series(s)], [bool(x) for x in Rule(short).series(s)]


def filter_arrays(s: Series, tf: str, spec: list) -> tuple[list, list]:
    n = len(s)
    fl, fs = [True] * n, [True] * n
    for part in spec:
        if part[0] == "htf":
            hs, idx = s.htf(HTF[tf])
            a, b = Rule(part[1]).series(hs), Rule(part[2]).series(hs)
            al = [j >= 0 and bool(a[j]) for j in idx]
            bs = [j >= 0 and bool(b[j]) for j in idx]
        else:
            al, bs = bool_arrays(s, tf, part[0], part[1])
        fl = [x and y for x, y in zip(fl, al)]
        fs = [x and y for x, y in zip(fs, bs)]
    return fl, fs


class Ctx:
    def __init__(self, s: Series):
        self.s = s
        n = len(s)
        self.n = n
        self.o, self.h, self.l, self.c, self.t = s.o, s.h, s.l, s.c, s.t
        self.atr = s.get("atr", 14)
        self.lo11 = [min(s.l[max(0, i - 10): i + 1]) for i in range(n)]
        self.hi11 = [max(s.h[max(0, i - 10): i + 1]) for i in range(n)]


def signal_list(L: list, S: list, start: int = START) -> list[tuple[int, int]]:
    out = []
    for i in range(start, len(L)):
        if L[i]:
            out.append((i, 1))
        elif S[i]:
            out.append((i, -1))
    return out


def simulate(cx: Ctx, sigs: list[tuple[int, int]], sl_atr: float, tp: tuple, mode: str, max_bars: int,
             fee_pct: float = FEE_PCT) -> list[tuple[int, int, float, int]]:
    """Same model as run_backtest. Returns [(entry_i, exit_i, r, side)]."""
    o, h, l, c, atr, n = cx.o, cx.h, cx.l, cx.c, cx.atr, cx.n
    out = []
    free = 0
    fee2 = 2 * fee_pct / 100
    for i, side in sigs:
        if i < free or i + 1 >= n:
            continue
        a = atr[i] or (h[i] - l[i]) or c[i] * 0.01
        e0 = c[i]
        if side == 1:
            sw = cx.lo11[i]
            sl = min(e0 - sl_atr * a, sw - 0.1 * a) if e0 - sw < 3 * a else e0 - sl_atr * a
            t1, t2 = e0 + tp[0] * a, e0 + tp[1] * a
        else:
            sw = cx.hi11[i]
            sl = max(e0 + sl_atr * a, sw + 0.1 * a) if sw - e0 < 3 * a else e0 + sl_atr * a
            t1, t2 = e0 - tp[0] * a, e0 - tp[1] * a
        entry = o[i + 1]
        sh = entry - e0
        sl0, t1, t2 = sl + sh, t1 + sh, t2 + sh
        risk = abs(entry - sl0) or 1e-9
        stop = sl0
        half = False
        r = 0.0
        ei = i + 1
        j = ei
        done = False
        while j < n:
            hi, lo = h[j], l[j]
            px = None
            if side == 1:
                if lo <= stop:
                    px = stop
                elif mode == "partial" and not half and hi >= t1:
                    half = True
                    r += 0.5 * (t1 - entry) / risk
                    stop = entry
                    if hi >= t2:
                        px = t2
                elif hi >= (t2 if half else t1):
                    px = t2 if half else t1
                elif j - ei >= max_bars:
                    px = c[j]
            else:
                if hi >= stop:
                    px = stop
                elif mode == "partial" and not half and lo <= t1:
                    half = True
                    r += 0.5 * (entry - t1) / risk
                    stop = entry
                    if lo <= t2:
                        px = t2
                elif lo <= (t2 if half else t1):
                    px = t2 if half else t1
                elif j - ei >= max_bars:
                    px = c[j]
            if px is not None:
                frac = 0.5 if half else 1.0
                r += frac * ((px - entry) if side == 1 else (entry - px)) / risk
                rf = abs(entry - sl0) / entry or 1e-9
                r -= fee2 / rf
                out.append((ei, j, r, side))
                free = j + 1
                done = True
                break
            j += 1
        if not done:
            break  # open at end of data: not counted (same as run_backtest)
    return out


def agg(rs: list[float]) -> dict:
    n = len(rs)
    if not n:
        return {"n": 0, "w": 0, "gp": 0.0, "gl": 0.0, "sr": 0.0, "sr2": 0.0}
    gp = sum(r for r in rs if r > 0)
    gl = -sum(r for r in rs if r <= 0)
    return {"n": n, "w": sum(1 for r in rs if r > 0), "gp": gp, "gl": gl, "sr": sum(rs), "sr2": sum(r * r for r in rs)}


def run(tf: str, sym: str, entries=None, filters=None, exits=None) -> dict:
    s = load_series(sym, tf)
    cx = Ctx(s)
    n = len(s)
    split = int(n * SPLIT)
    mid = split + (n - split) // 2
    res = {}
    fcache = {}
    for en, (lg, st) in (entries or ENTRIES).items():
        if en.startswith("vwap") and tf == "4h":
            continue
        if en == "builtin_vwap_reclaim" and tf == "4h":
            continue
        L, S = bool_arrays(s, tf, lg, st)
        for fn, spec in (filters or FILTERS).items():
            if fn not in fcache:
                fcache[fn] = filter_arrays(s, tf, spec)
            fl, fs = fcache[fn]
            sigs = signal_list([a and b for a, b in zip(L, fl)], [a and b for a, b in zip(S, fs)])
            for ex in (exits or EXITS):
                tr = simulate(cx, sigs, *ex)
                key = f"{en}|{fn}|{ex[0]}|{ex[1][0]}-{ex[1][1]}|{ex[2]}|{ex[3]}"
                res[key] = {"is": agg([t[2] for t in tr if t[0] < split]),
                            "oa": agg([t[2] for t in tr if split <= t[0] < mid]),
                            "ob": agg([t[2] for t in tr if t[0] >= mid])}
    return {"tf": tf, "sym": sym, "bars": n, "split_t": s.t[split], "end_t": s.t[-1], "start_t": s.t[0], "res": res}


if __name__ == "__main__":
    tf, sym = sys.argv[1], sys.argv[2]
    os.makedirs(os.path.join(HERE, "results"), exist_ok=True)
    out = os.path.join(HERE, "results", f"{tf}_{sym}.json")
    import time
    t0 = time.time()
    r = run(tf, sym)
    json.dump(r, open(out, "w"))
    print(tf, sym, len(r["res"]), "configs", round(time.time() - t0, 1), "s", flush=True)
