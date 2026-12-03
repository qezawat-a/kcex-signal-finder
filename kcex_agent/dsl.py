"""A tiny, safe rule language for user-defined strategies and indicator alerts.

Examples
    rsi(14) < 30 and close > ema(200)
    crosses_above(ema(9), ema(21)) and adx(14) > 20
    close > bb_upper(20, 2) and volume > 1.5 * vol_sma(20)
    supertrend_dir(10, 3) == 1 and shift(supertrend_dir(10, 3), 1) == -1
    change(4) > 3            # % change over the last 4 bars

Values: open high low close volume hl2 hlc3, numbers, functions below, + - * / ( ),
comparisons < <= > >= == !=, logic and/or/not. No Python eval - parsed by hand.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from . import indicators as ta

FUNCS_DOC = {
    "sma(n) ema(n) wma(n)": "moving averages of close",
    "rsi(n=14)": "RSI", "macd(f=12,s=26,sig=9) macd_signal(..) macd_hist(..)": "MACD",
    "bb_upper(n=20,k=2) bb_mid bb_lower bb_width": "Bollinger bands (width in %)",
    "atr(n=14) atr_pct(n=14)": "ATR and ATR as % of close",
    "supertrend(n=10,m=3) supertrend_dir(n=10,m=3)": "Supertrend line and direction (1/-1)",
    "vwap()": "session VWAP (UTC day)",
    "tenkan() kijun() cloud_top() cloud_bottom()": "Ichimoku",
    "adx(n=14) plus_di(n) minus_di(n)": "ADX / DMI",
    "stochrsi_k() stochrsi_d()": "Stochastic RSI",
    "obv()": "On-balance volume", "donchian_high(n=20) donchian_low(n=20)": "previous N-bar high/low",
    "vol_sma(n=20)": "volume SMA", "change(n=1)": "% change over n bars", "highest(x,n) lowest(x,n)": "rolling max/min",
    "shift(x,n=1)": "value n bars ago", "crosses_above(a,b) crosses_below(a,b)": "cross events",
    "rsi_div() macd_div()": "regular divergence: 1 bullish, -1 bearish, 0 none", "abs(x) min(a,b) max(a,b)": "math",
}

_TOKEN = re.compile(r"\s*(?:(\d+\.?\d*(?:e-?\d+)?)|([A-Za-z_][A-Za-z_0-9]*)|(<=|>=|==|!=|&&|\|\||[-+*/(),<>!]))")


class DSLError(ValueError):
    pass


def tokenize(src: str) -> list[tuple[str, str]]:
    pos, out = 0, []
    src = src.strip()
    while pos < len(src):
        m = _TOKEN.match(src, pos)
        if not m or m.end() == pos:
            raise DSLError(f"unexpected character at {pos}: {src[pos:pos + 10]!r}")
        num, name, op = m.groups()
        if num is not None:
            out.append(("num", num))
        elif name is not None:
            low = name.lower()
            out.append(("op", low) if low in ("and", "or", "not") else ("name", low))
        else:
            out.append(("op", {"&&": "and", "||": "or", "!": "not"}.get(op, op)))
        pos = m.end()
    return out


class Parser:
    def __init__(self, src: str):
        self.toks = tokenize(src)
        self.i = 0
        if not self.toks:
            raise DSLError("empty expression")

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self, val=None):
        t = self.peek()
        if val is not None and t[1] != val:
            raise DSLError(f"expected {val!r} got {t[1]!r}")
        self.i += 1
        return t

    def parse(self):
        node = self.or_()
        if self.i != len(self.toks):
            raise DSLError(f"unexpected token {self.peek()[1]!r}")
        return node

    def or_(self):
        n = self.and_()
        while self.peek() == ("op", "or"):
            self.take()
            n = ("or", n, self.and_())
        return n

    def and_(self):
        n = self.not_()
        while self.peek() == ("op", "and"):
            self.take()
            n = ("and", n, self.not_())
        return n

    def not_(self):
        if self.peek() == ("op", "not"):
            self.take()
            return ("not", self.not_())
        return self.cmp()

    def cmp(self):
        n = self.add()
        t = self.peek()
        if t[0] == "op" and t[1] in ("<", "<=", ">", ">=", "==", "!="):
            self.take()
            n = ("cmp", t[1], n, self.add())
        return n

    def add(self):
        n = self.mul()
        while self.peek()[1] in ("+", "-") and self.peek()[0] == "op":
            op = self.take()[1]
            n = ("bin", op, n, self.mul())
        return n

    def mul(self):
        n = self.unary()
        while self.peek()[1] in ("*", "/") and self.peek()[0] == "op":
            op = self.take()[1]
            n = ("bin", op, n, self.unary())
        return n

    def unary(self):
        if self.peek() == ("op", "-"):
            self.take()
            return ("neg", self.unary())
        return self.atom()

    def atom(self):
        kind, val = self.take()
        if kind == "num":
            return ("num", float(val))
        if kind == "name":
            if self.peek() == ("op", "("):
                self.take("(")
                args = []
                if self.peek() != ("op", ")"):
                    args.append(self.or_())
                    while self.peek() == ("op", ","):
                        self.take()
                        args.append(self.or_())
                self.take(")")
                if val not in FUNCTIONS and val not in SPECIAL:
                    raise DSLError(f"unknown function {val}()")
                return ("call", val, args)
            if val not in PRICE_FIELDS:
                raise DSLError(f"unknown name {val!r}")
            return ("field", val)
        if (kind, val) == ("op", "("):
            n = self.or_()
            self.take(")")
            return n
        raise DSLError(f"unexpected {val!r}")


PRICE_FIELDS = {"open", "high", "low", "close", "volume", "hl2", "hlc3", "quote_volume"}


def _ints(args: list, defaults: list) -> list:
    vals = list(defaults)
    for i, a in enumerate(args[: len(defaults)]):
        vals[i] = a
    return vals


def _div_series(close, osc, left=3, right=3) -> list[float]:
    """Incremental regular-divergence series: value at bar i uses only data <= i."""
    n = len(close)
    out = [0.0] * n
    lows: list[int] = []
    highs: list[int] = []
    for i in range(left + right, n):
        p = i - right
        w = close[p - left: i + 1]
        if osc[p] is not None:
            if close[p] == min(w):
                lows.append(p)
                if len(lows) >= 2:
                    a, b = lows[-2], lows[-1]
                    if close[b] < close[a] and osc[b] > osc[a] and b - a <= 60:
                        out[i] = 1.0
            if close[p] == max(w):
                highs.append(p)
                if len(highs) >= 2:
                    a, b = highs[-2], highs[-1]
                    if close[b] > close[a] and osc[b] < osc[a] and b - a <= 60:
                        out[i] = -1.0
    return out


# series functions: (Series, evaluated-constant-args) -> list
FUNCTIONS: dict[str, Callable[..., list]] = {
    "sma": lambda s, n=20: s.get("sma", int(n)),
    "ema": lambda s, n=20: s.get("ema", int(n)),
    "wma": lambda s, n=20: s.get("wma", int(n)),
    "rsi": lambda s, n=14: s.get("rsi", int(n)),
    "macd": lambda s, f=12, sl=26, g=9: s.get("macd", int(f), int(sl), int(g))[0],
    "macd_signal": lambda s, f=12, sl=26, g=9: s.get("macd", int(f), int(sl), int(g))[1],
    "macd_hist": lambda s, f=12, sl=26, g=9: s.get("macd", int(f), int(sl), int(g))[2],
    "bb_upper": lambda s, n=20, k=2: s.get("bb", int(n), float(k))[0],
    "bb_mid": lambda s, n=20, k=2: s.get("bb", int(n), float(k))[1],
    "bb_lower": lambda s, n=20, k=2: s.get("bb", int(n), float(k))[2],
    "bb_width": lambda s, n=20, k=2: s.get("bb", int(n), float(k))[3],
    "atr": lambda s, n=14: s.get("atr", int(n)),
    "atr_pct": lambda s, n=14: [None if a is None else a / c * 100 for a, c in zip(s.get("atr", int(n)), s.c)],
    "supertrend": lambda s, n=10, m=3: s.get("supertrend", int(n), float(m))[0],
    "supertrend_dir": lambda s, n=10, m=3: s.get("supertrend", int(n), float(m))[1],
    "vwap": lambda s: s.get("vwap"),
    "tenkan": lambda s: s.get("ichimoku")[0],
    "kijun": lambda s: s.get("ichimoku")[1],
    "cloud_top": lambda s: [None if a is None or b is None else max(a, b) for a, b in zip(*s.get("ichimoku")[2:])],
    "cloud_bottom": lambda s: [None if a is None or b is None else min(a, b) for a, b in zip(*s.get("ichimoku")[2:])],
    "adx": lambda s, n=14: s.get("adx", int(n))[0],
    "plus_di": lambda s, n=14: s.get("adx", int(n))[1],
    "minus_di": lambda s, n=14: s.get("adx", int(n))[2],
    "stochrsi_k": lambda s: s.get("stochrsi")[0],
    "stochrsi_d": lambda s: s.get("stochrsi")[1],
    "obv": lambda s: s.get("obv"),
    "donchian_high": lambda s, n=20: s.get("donchian", int(n))[0],
    "donchian_low": lambda s, n=20: s.get("donchian", int(n))[1],
    "vol_sma": lambda s, n=20: s.get("volsma", int(n)),
    "change": lambda s, n=1: [None if i < int(n) or not s.c[i - int(n)] else (s.c[i] / s.c[i - int(n)] - 1) * 100
                              for i in range(len(s.c))],
    "rsi_div": lambda s: s._cache.setdefault(("rsidiv", ()), _div_series(s.c, s.get("rsi", 14))),
    "macd_div": lambda s: s._cache.setdefault(("macddiv", ()), _div_series(s.c, s.get("macd", 12, 26, 9)[2])),
}
# functions taking expression arguments
SPECIAL = {"shift", "crosses_above", "crosses_below", "highest", "lowest", "abs", "min", "max"}


class Rule:
    """Compiled expression. ``rule.at(series, i)`` -> value at bar i (bool/float/None)."""

    def __init__(self, src: str):
        self.src = src
        self.ast = Parser(src).parse()

    def at(self, s: Any, i: int) -> Any:
        return _ev(self.ast, s, i)

    def last(self, s: Any) -> Any:
        return self.at(s, len(s) - 1)

    def series(self, s: Any) -> list:
        """Value of the rule at every bar (same semantics as ``at``, computed in one pass per node).
        Cached on the Series, so backtests over long histories stay fast."""
        key = ("rule", self.src)
        out = s._cache.get(key)
        if out is None:
            out = _ev_vec(self.ast, s, len(s))
            s._cache[key] = out
        return out

    def warmup(self) -> int:
        return _warm(self.ast)


def _const(node) -> float:
    if node[0] == "num":
        return node[1]
    if node[0] == "neg":
        return -_const(node[1])
    raise DSLError("indicator parameters must be numbers")


def _ev(node, s, i):
    k = node[0]
    if i < 0:
        return None
    if k == "num":
        return node[1]
    if k == "field":
        f = node[1]
        if f == "hl2":
            return (s.h[i] + s.l[i]) / 2
        if f == "hlc3":
            return (s.h[i] + s.l[i] + s.c[i]) / 3
        return {"open": s.o, "high": s.h, "low": s.l, "close": s.c, "volume": s.v, "quote_volume": s.q}[f][i]
    if k == "neg":
        v = _ev(node[1], s, i)
        return None if v is None else -v
    if k == "bin":
        a, b = _ev(node[2], s, i), _ev(node[3], s, i)
        if a is None or b is None:
            return None
        op = node[1]
        if op == "+": return a + b
        if op == "-": return a - b
        if op == "*": return a * b
        return None if b == 0 else a / b
    if k == "cmp":
        a, b = _ev(node[2], s, i), _ev(node[3], s, i)
        if a is None or b is None:
            return False
        return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b, "==": abs(a - b) < 1e-12, "!=": abs(a - b) >= 1e-12}[node[1]]
    if k == "and":
        return bool(_ev(node[1], s, i)) and bool(_ev(node[2], s, i))
    if k == "or":
        return bool(_ev(node[1], s, i)) or bool(_ev(node[2], s, i))
    if k == "not":
        return not bool(_ev(node[1], s, i))
    if k == "call":
        name, args = node[1], node[2]
        if name in FUNCTIONS:
            key = ("dsl", name, tuple(_const(a) for a in args))
            ser = s._cache.get(key)
            if ser is None:
                ser = FUNCTIONS[name](s, *[_const(a) for a in args])
                s._cache[key] = ser
            return ser[i] if i < len(ser) else None
        if name == "shift":
            n = int(_const(args[1])) if len(args) > 1 else 1
            return _ev(args[0], s, i - n)
        if name in ("crosses_above", "crosses_below"):
            a0, a1 = _ev(args[0], s, i - 1), _ev(args[0], s, i)
            b0, b1 = _ev(args[1], s, i - 1), _ev(args[1], s, i)
            if None in (a0, a1, b0, b1):
                return False
            return (a0 <= b0 and a1 > b1) if name == "crosses_above" else (a0 >= b0 and a1 < b1)
        if name in ("highest", "lowest"):
            n = int(_const(args[1])) if len(args) > 1 else 20
            vals = [_ev(args[0], s, j) for j in range(max(0, i - n + 1), i + 1)]
            vals = [v for v in vals if v is not None]
            if not vals:
                return None
            return max(vals) if name == "highest" else min(vals)
        if name == "abs":
            v = _ev(args[0], s, i)
            return None if v is None else abs(v)
        if name in ("min", "max"):
            vals = [_ev(a, s, i) for a in args]
            if any(v is None for v in vals):
                return None
            return min(vals) if name == "min" else max(vals)
    raise DSLError(f"bad node {node}")


def _shift_list(xs: list, k: int) -> list:
    n = len(xs)
    if k <= 0:
        return list(xs)
    if k >= n:
        return [None] * n
    return [None] * k + list(xs[: n - k])


def _ev_vec(node, s, n: int) -> list:
    """Vectorised twin of ``_ev``: returns the node's value for bars 0..n-1."""
    k = node[0]
    if k == "num":
        return [node[1]] * n
    if k == "field":
        f = node[1]
        if f == "hl2":
            return [(a + b) / 2 for a, b in zip(s.h, s.l)]
        if f == "hlc3":
            return [(a + b + c) / 3 for a, b, c in zip(s.h, s.l, s.c)]
        return list({"open": s.o, "high": s.h, "low": s.l, "close": s.c, "volume": s.v, "quote_volume": s.q}[f][:n])
    if k == "neg":
        return [None if v is None else -v for v in _ev_vec(node[1], s, n)]
    if k == "bin":
        a, b = _ev_vec(node[2], s, n), _ev_vec(node[3], s, n)
        op = node[1]
        if op == "+":
            return [None if x is None or y is None else x + y for x, y in zip(a, b)]
        if op == "-":
            return [None if x is None or y is None else x - y for x, y in zip(a, b)]
        if op == "*":
            return [None if x is None or y is None else x * y for x, y in zip(a, b)]
        return [None if x is None or y is None or y == 0 else x / y for x, y in zip(a, b)]
    if k == "cmp":
        a, b = _ev_vec(node[2], s, n), _ev_vec(node[3], s, n)
        op = node[1]
        f = {"<": lambda x, y: x < y, "<=": lambda x, y: x <= y, ">": lambda x, y: x > y, ">=": lambda x, y: x >= y,
             "==": lambda x, y: abs(x - y) < 1e-12, "!=": lambda x, y: abs(x - y) >= 1e-12}[op]
        return [False if x is None or y is None else f(x, y) for x, y in zip(a, b)]
    if k == "and":
        a, b = _ev_vec(node[1], s, n), _ev_vec(node[2], s, n)
        return [bool(x) and bool(y) for x, y in zip(a, b)]
    if k == "or":
        a, b = _ev_vec(node[1], s, n), _ev_vec(node[2], s, n)
        return [bool(x) or bool(y) for x, y in zip(a, b)]
    if k == "not":
        return [not bool(x) for x in _ev_vec(node[1], s, n)]
    if k == "call":
        name, args = node[1], node[2]
        if name in FUNCTIONS:
            consts = tuple(_const(a) for a in args)
            key = ("dsl", name, consts)
            ser = s._cache.get(key)
            if ser is None:
                ser = FUNCTIONS[name](s, *consts)
                s._cache[key] = ser
            ser = list(ser[:n])
            return ser + [None] * (n - len(ser))
        if name == "shift":
            k2 = int(_const(args[1])) if len(args) > 1 else 1
            return _shift_list(_ev_vec(args[0], s, n), k2)
        if name in ("crosses_above", "crosses_below"):
            a, b = _ev_vec(args[0], s, n), _ev_vec(args[1], s, n)
            a0, b0 = _shift_list(a, 1), _shift_list(b, 1)
            out = []
            for x0, x1, y0, y1 in zip(a0, a, b0, b):
                if x0 is None or x1 is None or y0 is None or y1 is None:
                    out.append(False)
                elif name == "crosses_above":
                    out.append(x0 <= y0 and x1 > y1)
                else:
                    out.append(x0 >= y0 and x1 < y1)
            return out
        if name in ("highest", "lowest"):
            w = int(_const(args[1])) if len(args) > 1 else 20
            xs = _ev_vec(args[0], s, n)
            fn = max if name == "highest" else min
            out = []
            for i in range(n):
                vals = [v for v in xs[max(0, i - w + 1): i + 1] if v is not None]
                out.append(fn(vals) if vals else None)
            return out
        if name == "abs":
            return [None if v is None else abs(v) for v in _ev_vec(args[0], s, n)]
        if name in ("min", "max"):
            cols = [_ev_vec(a, s, n) for a in args]
            fn = min if name == "min" else max
            return [None if any(v is None for v in row) else fn(row) for row in zip(*cols)]
    raise DSLError(f"bad node {node}")


def _warm(node) -> int:
    k = node[0]
    if k in ("num", "field"):
        return 1
    if k == "call":
        consts = []
        for a in node[2]:
            try:
                consts.append(_const(a))
            except DSLError:
                consts.append(0)
        base = max([int(c) for c in consts] + [1])
        if node[1] in ("macd", "macd_signal", "macd_hist", "macd_div"):
            base = 40
        if node[1] in ("tenkan", "kijun", "cloud_top", "cloud_bottom"):
            base = 80
        if node[1] in ("stochrsi_k", "stochrsi_d", "rsi_div"):
            base = 35
        if node[1] in ("adx", "plus_di", "minus_di"):
            base *= 3
        return base + max([_warm(a) for a in node[2]] + [0]) + 2
    return max(_warm(c) for c in node[1:] if isinstance(c, tuple)) if any(isinstance(c, tuple) for c in node[1:]) else 1


def normalize_condition(cond: Any) -> str:
    """Accept str / {'all':[...]} / {'any':[...]} / list (=all) and return an expression string."""
    if cond is None:
        return ""
    if isinstance(cond, str):
        return cond
    if isinstance(cond, list):
        return " and ".join(f"({normalize_condition(c)})" for c in cond)
    if isinstance(cond, dict):
        if "all" in cond:
            return " and ".join(f"({normalize_condition(c)})" for c in cond["all"])
        if "any" in cond:
            return " or ".join(f"({normalize_condition(c)})" for c in cond["any"])
        if {"left", "op", "right"} <= set(cond):
            return f"{cond['left']} {cond['op']} {cond['right']}"
    raise DSLError(f"cannot understand condition {cond!r}")


def validate(expr: str) -> str | None:
    try:
        Rule(expr)
        return None
    except DSLError as e:
        return str(e)
