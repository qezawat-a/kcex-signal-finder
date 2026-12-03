"""Researched best_* presets, higher-timeframe filters, vectorised DSL and strategy scans."""
import pytest

from kcex_agent.agent.tools import call_tool
from kcex_agent.alerts import parse_alert_text
from kcex_agent.backtest import run_backtest
from kcex_agent.dsl import Rule
from kcex_agent.indicators import Series
from kcex_agent.scanner import CONDITIONS, PRESETS
from kcex_agent.strategies import BEST, BEST_NAMES, BUILTIN, Strategy, get_strategy, list_strategies
from conftest import run, synthetic_klines


def test_best_presets_registered_and_valid():
    assert len(BEST_NAMES) >= 3
    names = {s["name"] for s in list_strategies()}
    for n in BEST_NAMES:
        assert n.startswith("best_") and n in BUILTIN and n in names
        st = get_strategy(n)
        assert st.timeframe in ("1h", "4h")
        assert st.mode in ("tp1", "partial")
        assert st.research["oos_trades"] >= 30 and st.research["oos_pf"] > 1
        assert st.lookback(3600 if st.timeframe == "1h" else 14400) >= 300
        # round trip keeps the htf filter and mode
        again = Strategy.from_dict(st.to_dict(), n)
        assert (again.htf, again.htf_long, again.htf_short, again.mode) == (st.htf, st.htf_long, st.htf_short, st.mode)


def test_vectorised_rule_matches_bar_by_bar():
    ks = synthetic_klines(900)
    exprs = [d[k] for d in BUILTIN.values() for k in ("long", "short") if d.get(k)]
    exprs += [c[1] for c in CONDITIONS.values()] + ["not shift(close > ema(20), 3)", "close / 0 > 1 or hl2 > hlc3"]
    for e in exprs:
        r = Rule(e)
        vec = r.series(Series(ks))
        s2 = Series(ks)
        assert [r.at(s2, i) for i in range(len(ks))] == vec, e


def test_htf_resample_has_no_lookahead():
    ks = synthetic_klines(400, start=1_700_006_400, step=900)  # start aligned to an hour
    s = Series(ks)
    hs, idx = s.htf(3600)
    for i, t in enumerate(s.t):
        j = idx[i]
        close_i = t + 900
        if j >= 0:
            assert hs.t[j] + 3600 <= close_i  # that HTF bar had closed
            members = [k for k in ks if hs.t[j] <= k.t < hs.t[j] + 3600]
            assert hs.h[j] == max(k.h for k in members) and hs.c[j] == members[-1].c
        if j + 1 < len(hs):
            assert hs.t[j + 1] + 3600 > close_i  # and it is the latest one that had
    # the 4th 15m bar of each hour completes that hour
    assert idx[3] == 0 and idx[2] == -1 and idx[4] == 0 and idx[7] == 1


@pytest.mark.parametrize("name", BEST_NAMES)
def test_best_signals_equal_signal_at(name):
    st = get_strategy(name)
    step = 3600 if st.timeframe == "1h" else 14400
    ks = synthetic_klines(1500, start=1_699_920_000, step=step)
    s = Series(ks)
    fast = st.signals(s)
    slow = [st.signal_at(s, i) for i in range(len(ks))]
    assert fast == slow


def test_htf_filter_blocks_counter_trend_signals():
    ks = synthetic_klines(1200, start=1_699_920_000, step=3600)
    base = Strategy(name="b", long="close > 0", short="")
    filt = Strategy(name="f", long="close > 0", short="", htf="4h", htf_long="close > ema(20)")
    s = Series(ks)
    hs, idx = s.htf(14400)
    up = Rule("close > ema(20)").series(hs)
    sig = filt.signals(s)
    assert base.signals(s).count("LONG") == len(ks)
    for i, x in enumerate(sig):
        assert (x == "LONG") == (idx[i] >= 0 and bool(up[idx[i]]))
    assert 0 < sig.count("LONG") < len(ks)


def test_htf_requires_timeframe():
    with pytest.raises(ValueError):
        Strategy(name="x", long="close > 0", htf_long="close > ema(50)")


@pytest.mark.parametrize("name", BEST_NAMES)
def test_best_preset_backtest_runs(name):
    st = get_strategy(name)
    step = 3600 if st.timeframe == "1h" else 14400
    r = run_backtest(synthetic_klines(2500, start=1_699_920_000, step=step), st, "TEST_USDT", st.timeframe,
                     mode=st.mode, fee_pct=0.03)
    assert r.trades == r.wins + r.losses == r.long_trades + r.short_trades
    assert r.max_drawdown_r >= 0


def test_backtest_tool_uses_preset_mode_and_tf(app):
    r = run(call_tool(app, "backtest", {"symbol": "ETH", "strategy": "best_bb_squeeze_st_1h", "days": 5}))
    assert "error" not in r and r["timeframe"] == "1h" and r["strategy"] == "best_bb_squeeze_st_1h"


def test_strategy_alert_defaults_to_preset_timeframe():
    k, sym, p = parse_alert_text("sol strategy best_supertrend_daily_4h")
    assert (k, sym, p["strategy"], p["timeframe"]) == ("strategy", "SOL_USDT", "best_supertrend_daily_4h", "4h")
    assert parse_alert_text("sol strategy ema_cross")[2]["timeframe"] == "15m"
    assert parse_alert_text("sol strategy best_bb_squeeze_st_1h 4h")[2]["timeframe"] == "4h"


def test_scanner_strategy_presets(app):
    assert "best_signals" in PRESETS and all(n in PRESETS for n in BEST_NAMES)
    res = run(app.scanner.scan({"symbols": ["BTC", "ETH", "SOL"]}, "best_signals"))
    assert res["strategies"] == PRESETS["best_signals"]["strategy"]
    for h in res["hits"]:
        assert h["metrics"]["strategy_signals"]
    # an always-true strategy must hit every symbol with levels attached
    res = run(app.scanner.scan({"strategy": "close > 0", "symbols": ["BTC", "ETH"], "timeframe": "1h"}))
    assert res["count"] == 2
    sg = res["hits"][0]["metrics"]["strategy_signals"][0]
    assert sg["side"] == "LONG" and sg["timeframe"] == "1h" and sg["sl"] < sg["entry"] < sg["tp1"]
    assert "↳" in res["_objs"][0].line()


def test_scan_alert_with_best_preset(app):
    app.store.alert_add("scanner", "*", {"preset": "best_signals"}, once=False, cooldown=0)
    run(app.alerts.check_all())  # must not raise; hits depend on data
    app.store.alert_add("scanner", "*", {"strategy": "close > 0", "symbols": ["BTC"], "timeframe": "1h"},
                        once=False, cooldown=0)
    fires = run(app.alerts.check_all())
    assert any(f.kind == "scanner" and f.symbol == "BTC_USDT" for f in fires)


def test_strategy_alert_fires_for_preset_style_strategy(app):
    app.store.strategy_save("always", {"long": "close > 0", "timeframe": "1h", "htf": "4h",
                                       "htf_long": "close > 0", "mode": "partial"})
    st = get_strategy("always", app.store)
    assert st.htf == "4h" and st.mode == "partial"
    app.store.alert_add("strategy", "ETH_USDT", {"strategy": "always", "timeframe": None}, once=False, cooldown=0)
    fires = run(app.alerts.check_all())
    assert any(f.kind == "strategy" for f in fires)


def test_save_strategy_tool_accepts_htf(app):
    r = run(call_tool(app, "save_strategy", {"name": "mine_htf", "long": "rsi(14) < 30", "timeframe": "1h",
                                             "htf": "4h", "htf_long": "close > ema(50)", "mode": "partial"}))
    assert r["saved"]["htf"] == "4h" and r["saved"]["mode"] == "partial"
    bad = run(call_tool(app, "save_strategy", {"name": "x2", "long": "close > 0", "htf_long": "close > ema(50)"}))
    assert "error" in bad
