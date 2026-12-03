"""Backtester on historical klines (signal research only - no orders anywhere).

Model: signal on bar close -> entry at next bar open -> exits checked on following bars
(SL first when SL and TP fall inside the same bar = conservative). One position at a
time. ``mode='tp1'`` exits all at TP1; ``mode='partial'`` takes 50% at TP1, moves the
stop to break-even and lets the rest run to TP2. Results in R multiples and in % of
equity when risking ``risk_pct`` per trade. Fees are charged per side on notional.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict

from .data.models import Kline
from .indicators import Series
from .strategies import Strategy


@dataclass
class Trade:
    side: str
    entry_i: int
    entry_t: int
    entry: float
    sl: float
    tp1: float
    tp2: float
    exit_i: int = -1
    exit_t: int = 0
    exit: float = 0.0
    reason: str = ""
    r: float = 0.0
    pct: float = 0.0


@dataclass
class Result:
    strategy: str
    symbol: str
    timeframe: str
    bars: int
    trades: int
    wins: int
    losses: int
    winrate: float
    profit_factor: float
    expectancy_r: float
    total_r: float
    max_drawdown_r: float
    return_pct: float
    max_drawdown_pct: float
    avg_bars_held: float
    long_trades: int
    short_trades: int
    source: str = ""
    start: int = 0
    end: int = 0
    trade_list: list[dict] = field(default_factory=list)

    def summary(self) -> str:
        return (f"{self.strategy} {self.symbol} {self.timeframe} [{self.source}] bars={self.bars} trades={self.trades} "
                f"winrate={self.winrate:.1f}% PF={self.profit_factor:.2f} expectancy={self.expectancy_r:+.2f}R "
                f"total={self.total_r:+.1f}R maxDD={self.max_drawdown_r:.1f}R return={self.return_pct:+.1f}% "
                f"(risk/trade) maxDD%={self.max_drawdown_pct:.1f}% L/S={self.long_trades}/{self.short_trades}")


def run_backtest(klines: list[Kline], strategy: Strategy, symbol: str = "", timeframe: str = "",
                 mode: str = "tp1", fee_pct: float = 0.02, risk_pct: float = 1.0, source: str = "",
                 keep_trades: int = 50) -> Result:
    s = Series(klines)
    n = len(s)
    trades: list[Trade] = []
    pos: Trade | None = None
    half_done = False
    start_i = min(strategy.warmup(), max(n - 2, 0))
    sigs = strategy.signals(s) if hasattr(strategy, "signals") else None
    i = start_i
    while i < n:
        if pos is not None:
            hi, lo = s.h[i], s.l[i]
            exit_px, reason = None, ""
            long_ = pos.side == "LONG"
            stop = pos.sl
            if (long_ and lo <= stop) or (not long_ and hi >= stop):
                exit_px, reason = stop, "BE" if half_done and stop == pos.entry else "SL"
            elif mode == "partial" and not half_done and ((long_ and hi >= pos.tp1) or (not long_ and lo <= pos.tp1)):
                half_done = True
                pos.r += 0.5 * _r(pos, pos.tp1)
                pos.sl = pos.entry
                if (long_ and hi >= pos.tp2) or (not long_ and lo <= pos.tp2):
                    exit_px, reason = pos.tp2, "TP2"
            elif (long_ and hi >= (pos.tp2 if half_done else pos.tp1)) or (not long_ and lo <= (pos.tp2 if half_done else pos.tp1)):
                exit_px, reason = (pos.tp2 if half_done else pos.tp1), ("TP2" if half_done else "TP1")
            elif i - pos.entry_i >= strategy.max_bars:
                exit_px, reason = s.c[i], "TIME"
            if exit_px is not None:
                frac = 0.5 if half_done else 1.0
                pos.r += frac * _r(pos, exit_px)
                risk_frac = abs(pos.entry - _orig_sl(pos)) / pos.entry or 1e-9
                fee_r = (2 * fee_pct / 100) / risk_frac
                pos.r -= fee_r
                pos.pct = pos.r * risk_pct
                pos.exit_i, pos.exit_t, pos.exit, pos.reason = i, s.t[i], exit_px, reason
                trades.append(pos)
                pos, half_done = None, False
            i += 1
            continue
        side = sigs[i] if sigs is not None else strategy.signal_at(s, i)
        if side and i + 1 < n:
            lv = strategy.levels(s, i, side)
            entry = s.o[i + 1]
            shift = entry - lv["entry"]
            t = Trade(side=side, entry_i=i + 1, entry_t=s.t[i + 1], entry=entry, sl=lv["sl"] + shift,
                      tp1=lv["tp1"] + shift, tp2=lv["tp2"] + shift)
            t._sl0 = t.sl  # type: ignore[attr-defined]
            pos = t
            i += 1
            continue
        i += 1

    wins = [t for t in trades if t.r > 0]
    losses = [t for t in trades if t.r <= 0]
    gp, gl = sum(t.r for t in wins), -sum(t.r for t in losses)
    eq = peak = dd = 0.0
    eqp = peakp = 100.0
    ddp = 0.0
    for t in trades:
        eq += t.r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
        eqp *= 1 + t.pct / 100
        peakp = max(peakp, eqp)
        ddp = max(ddp, (peakp - eqp) / peakp * 100)
    nt = len(trades)
    return Result(
        strategy=strategy.name, symbol=symbol, timeframe=timeframe or strategy.timeframe, bars=n, trades=nt,
        wins=len(wins), losses=len(losses), winrate=(len(wins) / nt * 100) if nt else 0.0,
        profit_factor=(gp / gl) if gl > 0 else (float("inf") if gp > 0 else 0.0),
        expectancy_r=(sum(t.r for t in trades) / nt) if nt else 0.0, total_r=sum(t.r for t in trades),
        max_drawdown_r=dd, return_pct=eqp - 100, max_drawdown_pct=ddp,
        avg_bars_held=(sum(t.exit_i - t.entry_i for t in trades) / nt) if nt else 0.0,
        long_trades=sum(1 for t in trades if t.side == "LONG"), short_trades=sum(1 for t in trades if t.side == "SHORT"),
        source=source, start=s.t[0] if n else 0, end=s.t[-1] if n else 0,
        trade_list=[{k: v for k, v in asdict(t).items()} for t in trades[-keep_trades:]])


def _orig_sl(t: Trade) -> float:
    return getattr(t, "_sl0", t.sl)


def _r(t: Trade, px: float) -> float:
    risk = abs(t.entry - _orig_sl(t)) or 1e-9
    return ((px - t.entry) if t.side == "LONG" else (t.entry - px)) / risk
