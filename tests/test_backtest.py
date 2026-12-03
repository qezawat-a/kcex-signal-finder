import pytest

from kcex_agent.backtest import run_backtest
from kcex_agent.data import kcex as kx
from kcex_agent.data.models import Kline
from kcex_agent.strategies import Strategy, get_strategy
from conftest import load, synthetic_klines


def test_backtest_stats_consistency():
    ks = synthetic_klines(1500)
    r = run_backtest(ks, get_strategy("ema_cross"), "TEST_USDT", "15m")
    assert r.trades == r.wins + r.losses
    assert r.trades == r.long_trades + r.short_trades
    if r.trades:
        assert 0 <= r.winrate <= 100
        assert r.expectancy_r == pytest.approx(r.total_r / r.trades)
        assert r.max_drawdown_r >= 0


def test_backtest_on_recorded_kcex_klines():
    ks = kx.parse_klines(load("kcex_kline_btc_min15.json"))
    assert len(ks) == 2000
    for name in ("ema_cross", "rsi_reversal", "supertrend_flip", "macd_trend"):
        r = run_backtest(ks, get_strategy(name), "BTC_USDT", "15m", source="kcex")
        assert r.bars == 2000
        assert "PF=" in r.summary()


def _bars(prices):
    prices = [(100, 100.2, 99.8, 100)] * 8 + list(prices)
    return [Kline(t=i * 60, o=o, h=h, l=l, c=c, v=100) for i, (o, h, l, c) in enumerate(prices)]


def test_deterministic_tp_and_sl():
    # signal on bar index 1 (close > 100.5), entry at bar 2 open = 101
    st = Strategy(name="t", long="close > 100.5 and shift(close, 1) <= 100.5", sl_atr=1.0, tp_atr=[1.0, 2.0], max_bars=10)
    st.levels = lambda s, i, side: {"entry": s.c[i], "sl": s.c[i] - 1, "tp1": s.c[i] + 1, "tp2": s.c[i] + 2, "rr": 1, "atr": 1}
    win = _bars([(100, 100.2, 99.8, 100), (100, 101, 99.9, 101), (101, 101.2, 100.8, 101), (101, 102.5, 100.9, 102.2)])
    r = run_backtest(win, st, fee_pct=0)
    assert r.trades == 1 and r.wins == 1 and r.trade_list[0]["reason"] == "TP1"
    assert r.trade_list[0]["r"] == pytest.approx(1.0)
    loss = _bars([(100, 100.2, 99.8, 100), (100, 101, 99.9, 101), (101, 101.2, 100.8, 101), (101, 101.1, 99.5, 99.8)])
    r = run_backtest(loss, st, fee_pct=0)
    assert r.trades == 1 and r.losses == 1 and r.trade_list[0]["reason"] == "SL"
    assert r.trade_list[0]["r"] == pytest.approx(-1.0)
    assert r.profit_factor == 0.0


def test_same_bar_sl_first_and_partial():
    st = Strategy(name="t", long="close > 100.5 and shift(close, 1) <= 100.5", max_bars=10)
    st.levels = lambda s, i, side: {"entry": s.c[i], "sl": s.c[i] - 1, "tp1": s.c[i] + 1, "tp2": s.c[i] + 2, "rr": 1, "atr": 1}
    both = _bars([(100, 100.2, 99.8, 100), (100, 101, 99.9, 101), (101, 102.5, 99.5, 101)])
    r = run_backtest(both, st, fee_pct=0)
    assert r.trade_list[0]["reason"] == "SL"  # conservative
    part = _bars([(100, 100.2, 99.8, 100), (100, 101, 99.9, 101), (101, 102.1, 100.9, 102), (102, 103.5, 101.9, 103.2)])
    r = run_backtest(part, st, mode="partial", fee_pct=0)
    assert r.trade_list[0]["reason"] == "TP2"
    assert r.trade_list[0]["r"] == pytest.approx(1.5)


def test_fees_reduce_result():
    ks = synthetic_klines(1500)
    a = run_backtest(ks, get_strategy("ema_cross"), fee_pct=0)
    b = run_backtest(ks, get_strategy("ema_cross"), fee_pct=0.1)
    if a.trades:
        assert b.total_r < a.total_r
