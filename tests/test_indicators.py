import math

import pytest

from kcex_agent import indicators as ta
from conftest import synthetic_klines


def test_sma_ema_basic():
    xs = [1, 2, 3, 4, 5, 6]
    assert ta.sma(xs, 3) == [None, None, 2.0, 3.0, 4.0, 5.0]
    e = ta.ema(xs, 3)
    assert e[2] == 2.0 and e[3] == pytest.approx(3.0) and e[5] == pytest.approx(5.0)


def test_rsi_extremes_and_range():
    up = [float(i) for i in range(50)]
    assert ta.rsi(up, 14)[-1] == 100.0
    down = [float(50 - i) for i in range(50)]
    assert ta.rsi(down, 14)[-1] == pytest.approx(0.0)
    ks = synthetic_klines(300)
    r = [x for x in ta.rsi([k.c for k in ks]) if x is not None]
    assert all(0 <= x <= 100 for x in r)


def test_rsi_matches_reference_wilder():
    # StockCharts Wilder example: first RSI 70.53 with rounded averages, 70.46 exact
    closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28,
              46.00, 46.03, 46.41, 46.22, 45.64]
    r = ta.rsi(closes, 14)
    assert r[14] == pytest.approx(70.46, abs=0.1)


def test_macd_relationship():
    c = [k.c for k in synthetic_klines(200)]
    line, sig, hist = ta.macd(c)
    i = len(c) - 1
    assert hist[i] == pytest.approx(line[i] - sig[i])


def test_bollinger_contains_mid():
    c = [k.c for k in synthetic_klines(100)]
    up, mid, lo, w = ta.bollinger(c)
    assert lo[-1] < mid[-1] < up[-1] and w[-1] > 0


def test_atr_supertrend_adx():
    ks = synthetic_klines(300)
    h, l, c = [k.h for k in ks], [k.l for k in ks], [k.c for k in ks]
    a = ta.atr(h, l, c)
    assert a[13] is not None and a[-1] > 0
    line, d = ta.supertrend(h, l, c)
    assert set(x for x in d if x is not None) <= {1, -1}
    adx, pdi, mdi = ta.adx(h, l, c)
    assert 0 <= adx[-1] <= 100 and pdi[-1] >= 0 and mdi[-1] >= 0


def test_vwap_resets_daily():
    ks = synthetic_klines(200, step=3600)
    v = ta.vwap([k.h for k in ks], [k.l for k in ks], [k.c for k in ks], [k.v for k in ks], [k.t for k in ks])
    # first bar of a new UTC day equals its typical price
    for i in range(1, len(ks)):
        if ks[i].t // 86400 != ks[i - 1].t // 86400:
            tp = (ks[i].h + ks[i].l + ks[i].c) / 3
            assert v[i] == pytest.approx(tp)
            break


def test_ichimoku_stochrsi_donchian_obv():
    ks = synthetic_klines(300)
    h, l, c, v = [k.h for k in ks], [k.l for k in ks], [k.c for k in ks], [k.v for k in ks]
    t, k, a, b = ta.ichimoku(h, l)
    assert t[-1] is not None and a[-1] is not None and b[-1] is not None
    kk, dd = ta.stoch_rsi(c)
    assert 0 <= kk[-1] <= 100 and 0 <= dd[-1] <= 100
    up, lo = ta.donchian(h, l, 20)
    assert up[-1] == max(h[-21:-1])
    assert len(ta.obv(c, v)) == len(c)


def test_crosses():
    a = [1, 2, 3, 4]
    b = [2.5, 2.5, 2.5, 2.5]
    assert ta.crossed_above(a, b, 2) and not ta.crossed_above(a, b, 3)
    assert ta.crossed_below([4, 3, 2], 2.5)


def test_divergence_detects_bullish():
    # price makes lower low, oscillator makes higher low
    close = [10, 9, 8, 7, 8, 9, 10, 9, 8, 6.5, 7.5, 8.5, 9, 9.5]
    osc = [50, 40, 30, 20, 30, 40, 50, 45, 35, 28, 35, 45, 50, 55]
    assert ta.divergence(close, osc, left=2, right=2) == "bullish"
