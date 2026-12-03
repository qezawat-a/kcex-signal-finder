"""Pure-Python technical indicators (no numpy needed - runs on Termux).

Every function returns a list aligned to the input; warm-up values are ``None``.
"""
from __future__ import annotations

import math
from typing import Sequence

Num = float | None


def _nn(xs: Sequence[Num]) -> list[float]:
    return [x for x in xs if x is not None]


def sma(xs: Sequence[float], n: int) -> list[Num]:
    out: list[Num] = [None] * len(xs)
    s = 0.0
    for i, x in enumerate(xs):
        s += x
        if i >= n:
            s -= xs[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema(xs: Sequence[Num], n: int) -> list[Num]:
    out: list[Num] = [None] * len(xs)
    k = 2 / (n + 1)
    prev: float | None = None
    buf: list[float] = []
    for i, x in enumerate(xs):
        if x is None:
            continue
        if prev is None:
            buf.append(x)
            if len(buf) == n:
                prev = sum(buf) / n
                out[i] = prev
            continue
        prev = x * k + prev * (1 - k)
        out[i] = prev
    return out


def rma(xs: Sequence[Num], n: int) -> list[Num]:
    """Wilder's moving average."""
    out: list[Num] = [None] * len(xs)
    prev: float | None = None
    buf: list[float] = []
    for i, x in enumerate(xs):
        if x is None:
            continue
        if prev is None:
            buf.append(x)
            if len(buf) == n:
                prev = sum(buf) / n
                out[i] = prev
            continue
        prev = (prev * (n - 1) + x) / n
        out[i] = prev
    return out


def wma(xs: Sequence[float], n: int) -> list[Num]:
    out: list[Num] = [None] * len(xs)
    d = n * (n + 1) / 2
    for i in range(n - 1, len(xs)):
        out[i] = sum(xs[i - n + 1 + j] * (j + 1) for j in range(n)) / d
    return out


def stdev(xs: Sequence[float], n: int) -> list[Num]:
    out: list[Num] = [None] * len(xs)
    for i in range(n - 1, len(xs)):
        w = xs[i - n + 1: i + 1]
        m = sum(w) / n
        out[i] = math.sqrt(sum((v - m) ** 2 for v in w) / n)
    return out


def rsi(close: Sequence[float], n: int = 14) -> list[Num]:
    gains: list[Num] = [None]
    losses: list[Num] = [None]
    for i in range(1, len(close)):
        d = close[i] - close[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    ag, al = rma(gains, n), rma(losses, n)
    out: list[Num] = []
    for g, l in zip(ag, al):
        if g is None or l is None:
            out.append(None)
        elif l == 0:
            out.append(100.0 if g > 0 else 50.0)
        else:
            out.append(100 - 100 / (1 + g / l))
    return out


def macd(close: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9):
    ef, es = ema(close, fast), ema(close, slow)
    line: list[Num] = [None if a is None or b is None else a - b for a, b in zip(ef, es)]
    sig = ema(line, signal)
    hist: list[Num] = [None if a is None or b is None else a - b for a, b in zip(line, sig)]
    return line, sig, hist


def bollinger(close: Sequence[float], n: int = 20, k: float = 2.0):
    mid, sd = sma(close, n), stdev(close, n)
    up = [None if m is None else m + k * s for m, s in zip(mid, sd)]
    lo = [None if m is None else m - k * s for m, s in zip(mid, sd)]
    width = [None if m in (None, 0) else (u - l) / m * 100 for m, u, l in zip(mid, up, lo)]
    return up, mid, lo, width


def true_range(high: Sequence[float], low: Sequence[float], close: Sequence[float]) -> list[float]:
    tr = [high[0] - low[0]] if high else []
    for i in range(1, len(close)):
        tr.append(max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1])))
    return tr


def atr(high, low, close, n: int = 14) -> list[Num]:
    return rma(true_range(high, low, close), n)


def supertrend(high, low, close, n: int = 10, mult: float = 3.0):
    """Returns (line, direction) where direction = 1 up-trend / -1 down-trend."""
    a = atr(high, low, close, n)
    line: list[Num] = [None] * len(close)
    direc: list[int | None] = [None] * len(close)
    fu = fl = None
    d = 1
    for i in range(len(close)):
        if a[i] is None:
            continue
        hl2 = (high[i] + low[i]) / 2
        bu, bl = hl2 + mult * a[i], hl2 - mult * a[i]
        if fu is None:
            fu, fl = bu, bl
        else:
            fu = bu if (bu < fu or close[i - 1] > fu) else fu
            fl = bl if (bl > fl or close[i - 1] < fl) else fl
        if d == 1 and close[i] < fl:
            d = -1
        elif d == -1 and close[i] > fu:
            d = 1
        line[i] = fl if d == 1 else fu
        direc[i] = d
    return line, direc


def vwap(high, low, close, volume, times: Sequence[int] | None = None, session_seconds: int = 86400) -> list[Num]:
    """Session VWAP, reset each UTC day when ``times`` (seconds) given; cumulative otherwise."""
    out: list[Num] = []
    pv = vv = 0.0
    cur_session = None
    for i in range(len(close)):
        if times is not None:
            s = times[i] // session_seconds
            if s != cur_session:
                pv = vv = 0.0
                cur_session = s
        tp = (high[i] + low[i] + close[i]) / 3
        pv += tp * volume[i]
        vv += volume[i]
        out.append(pv / vv if vv else tp)
    return out


def ichimoku(high, low, tenkan: int = 9, kijun: int = 26, senkou_b: int = 52):
    """Returns (tenkan, kijun, span_a, span_b) - spans NOT shifted forward (value for 'now'
    is the cloud projected from 26 bars ago, which is what price is compared with)."""
    def mid(n):
        out: list[Num] = [None] * len(high)
        for i in range(n - 1, len(high)):
            out[i] = (max(high[i - n + 1: i + 1]) + min(low[i - n + 1: i + 1])) / 2
        return out
    t, k, b = mid(tenkan), mid(kijun), mid(senkou_b)
    a = [None if x is None or y is None else (x + y) / 2 for x, y in zip(t, k)]
    shift = kijun
    span_a: list[Num] = [None] * shift + a[:-shift] if len(a) > shift else [None] * len(a)
    span_b: list[Num] = [None] * shift + b[:-shift] if len(b) > shift else [None] * len(b)
    return t, k, span_a, span_b


def adx(high, low, close, n: int = 14):
    """Returns (adx, +DI, -DI)."""
    pdm, mdm = [0.0], [0.0]
    for i in range(1, len(close)):
        up, dn = high[i] - high[i - 1], low[i - 1] - low[i]
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
    tr = true_range(high, low, close)
    atr_, sp, sm = rma(tr, n), rma(pdm, n), rma(mdm, n)
    pdi = [None if a in (None, 0) or p is None else 100 * p / a for a, p in zip(atr_, sp)]
    mdi = [None if a in (None, 0) or m is None else 100 * m / a for a, m in zip(atr_, sm)]
    dx = [None if p is None or m is None or p + m == 0 else 100 * abs(p - m) / (p + m) for p, m in zip(pdi, mdi)]
    return rma(dx, n), pdi, mdi


def stoch_rsi(close, rsi_n: int = 14, stoch_n: int = 14, k: int = 3, d: int = 3):
    r = rsi(close, rsi_n)
    raw: list[Num] = [None] * len(r)
    for i in range(len(r)):
        w = r[max(0, i - stoch_n + 1): i + 1]
        if len(w) < stoch_n or any(x is None for x in w):
            continue
        lo, hi = min(w), max(w)
        raw[i] = 50.0 if hi == lo else (r[i] - lo) / (hi - lo) * 100
    kk = _sma_none(raw, k)
    dd = _sma_none(kk, d)
    return kk, dd


def _sma_none(xs: Sequence[Num], n: int) -> list[Num]:
    out: list[Num] = [None] * len(xs)
    for i in range(len(xs)):
        w = xs[max(0, i - n + 1): i + 1]
        if len(w) == n and all(x is not None for x in w):
            out[i] = sum(w) / n  # type: ignore[arg-type]
    return out


def obv(close, volume) -> list[float]:
    out = [0.0]
    for i in range(1, len(close)):
        out.append(out[-1] + (volume[i] if close[i] > close[i - 1] else -volume[i] if close[i] < close[i - 1] else 0))
    return out


def donchian(high, low, n: int = 20):
    up: list[Num] = [None] * len(high)
    lo: list[Num] = [None] * len(high)
    for i in range(n, len(high)):  # previous n bars, excluding current (for breakouts)
        up[i] = max(high[i - n: i])
        lo[i] = min(low[i - n: i])
    return up, lo


def pivots(xs: Sequence[Num], left: int = 3, right: int = 3, kind: str = "low") -> list[int]:
    """Indices of confirmed swing lows/highs."""
    idx = []
    for i in range(left, len(xs) - right):
        v = xs[i]
        if v is None:
            continue
        w = [x for x in xs[i - left: i + right + 1] if x is not None]
        if kind == "low" and v == min(w):
            idx.append(i)
        if kind == "high" and v == max(w):
            idx.append(i)
    return idx


def divergence(close, osc: Sequence[Num], lookback: int = 60, left: int = 3, right: int = 3) -> str | None:
    """Detect the most recent regular divergence between price and an oscillator
    (RSI/MACD hist): 'bullish' (price LL, osc HL) / 'bearish' (price HH, osc LH) / None."""
    n = len(close)
    start = max(0, n - lookback)
    lows = [i for i in pivots(close, left, right, "low") if i >= start and osc[i] is not None]
    highs = [i for i in pivots(close, left, right, "high") if i >= start and osc[i] is not None]
    res = None
    if len(lows) >= 2:
        a, b = lows[-2], lows[-1]
        if close[b] < close[a] and osc[b] > osc[a] and n - 1 - b <= right + 5:  # type: ignore[operator]
            res = "bullish"
    if len(highs) >= 2:
        a, b = highs[-2], highs[-1]
        if close[b] > close[a] and osc[b] < osc[a] and n - 1 - b <= right + 5:  # type: ignore[operator]
            if res is None or b > lows[-1]:
                res = "bearish"
    return res


def crossed_above(a: Sequence[Num], b: Sequence[Num] | float, i: int = -1) -> bool:
    j = len(a) + i if i < 0 else i
    if j < 1:
        return False
    b0 = b if isinstance(b, (int, float)) else b[j - 1]
    b1 = b if isinstance(b, (int, float)) else b[j]
    if None in (a[j - 1], a[j], b0, b1):
        return False
    return a[j - 1] <= b0 and a[j] > b1  # type: ignore[operator]


def crossed_below(a: Sequence[Num], b: Sequence[Num] | float, i: int = -1) -> bool:
    j = len(a) + i if i < 0 else i
    if j < 1:
        return False
    b0 = b if isinstance(b, (int, float)) else b[j - 1]
    b1 = b if isinstance(b, (int, float)) else b[j]
    if None in (a[j - 1], a[j], b0, b1):
        return False
    return a[j - 1] >= b0 and a[j] < b1  # type: ignore[operator]


def last(xs: Sequence[Num], default=None):
    for x in reversed(xs):
        if x is not None:
            return x
    return default


class Series:
    """Convenience wrapper: lazy, cached indicators over a kline list."""

    def __init__(self, klines):
        self.k = klines
        self.t = [k.t for k in klines]
        self.o = [k.o for k in klines]
        self.h = [k.h for k in klines]
        self.l = [k.l for k in klines]
        self.c = [k.c for k in klines]
        self.v = [k.v for k in klines]
        self.q = [k.q for k in klines]
        self._cache: dict = {}

    def __len__(self):
        return len(self.c)

    def bar_seconds(self) -> int:
        """Bar length in seconds, inferred from the timestamps (smallest positive step)."""
        steps = [b - a for a, b in zip(self.t[:60], self.t[1:61]) if b > a]
        return min(steps) if steps else 0

    def htf(self, seconds: int):
        """Resample to a higher timeframe of ``seconds`` (UTC-aligned buckets).

        Returns ``(htf_series, idx)`` where ``idx[i]`` is the index of the last HTF bar that had
        fully CLOSED at the close of bar ``i`` (or -1), so a filter read through ``idx`` never
        looks ahead. Cached per Series.
        """
        key = ("htf", int(seconds))
        if key in self._cache:
            return self._cache[key]
        from types import SimpleNamespace
        step = self.bar_seconds() or seconds
        rows: list[list] = []
        bucket_of: list[int] = []
        for i, t in enumerate(self.t):
            b = t - t % seconds
            if not rows or rows[-1][0] != b:
                rows.append([b, self.o[i], self.h[i], self.l[i], self.c[i], self.v[i], self.q[i]])
            else:
                r = rows[-1]
                r[2] = max(r[2], self.h[i]); r[3] = min(r[3], self.l[i]); r[4] = self.c[i]
                r[5] += self.v[i]; r[6] += self.q[i]
            bucket_of.append(len(rows) - 1)
        idx = []
        for i, t in enumerate(self.t):
            j = bucket_of[i]
            closed = t + step >= rows[j][0] + seconds
            idx.append(j if closed else j - 1)
        hs = Series([SimpleNamespace(t=r[0], o=r[1], h=r[2], l=r[3], c=r[4], v=r[5], q=r[6]) for r in rows])
        self._cache[key] = (hs, idx)
        return hs, idx

    def get(self, name: str, *args):
        key = (name, args)
        if key not in self._cache:
            self._cache[key] = self._compute(name, args)
        return self._cache[key]

    def _compute(self, name: str, a: tuple):
        h, l, c, v = self.h, self.l, self.c, self.v
        if name == "sma": return sma(c, int(a[0]))
        if name == "ema": return ema(c, int(a[0]))
        if name == "wma": return wma(c, int(a[0]))
        if name == "rsi": return rsi(c, int(a[0]) if a else 14)
        if name == "macd": return macd(c, *(int(x) for x in a)) if a else macd(c)
        if name == "bb": return bollinger(c, int(a[0]) if a else 20, float(a[1]) if len(a) > 1 else 2.0)
        if name == "atr": return atr(h, l, c, int(a[0]) if a else 14)
        if name == "supertrend": return supertrend(h, l, c, int(a[0]) if a else 10, float(a[1]) if len(a) > 1 else 3.0)
        if name == "vwap": return vwap(h, l, c, v, self.t)
        if name == "ichimoku": return ichimoku(h, l)
        if name == "adx": return adx(h, l, c, int(a[0]) if a else 14)
        if name == "stochrsi": return stoch_rsi(c)
        if name == "obv": return obv(c, v)
        if name == "donchian": return donchian(h, l, int(a[0]) if a else 20)
        if name == "volsma": return sma(v, int(a[0]) if a else 20)
        raise KeyError(name)
