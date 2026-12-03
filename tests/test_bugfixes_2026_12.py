"""Regression tests for the Dec 2026 fixes (24h change, WS merge, tracker, tool args)."""
import json
import time

from kcex_agent.data import kcex as kx
from kcex_agent.data.manager import DataManager, _merge_ws_ticker
from kcex_agent.data.models import Kline
from kcex_agent.signals import SignalService
from kcex_agent.storage import Store
from conftest import FakeSource, load, run


def test_change_pct_is_rolling_24h_not_utc8_day():
    ts = {t.symbol: t for t in kx.parse_tickers(load("kcex_ticker_all.json"))}
    meme = ts["MEME_USDT"]
    # riseFallRate (UTC+8 day) = +4.86%, riseFallRatesOfTimezone[0] (rolling 24h) = +100.89%
    assert abs(meme.change_pct - 100.89) < 1e-6
    assert meme.open24 and abs(meme.last / meme.open24 - 1 - 1.0089) < 1e-9
    assert abs(ts["BTC_USDT"].change_pct - (-0.93)) < 1e-6


def test_ws_frame_keeps_24h_basis_funding_and_oi(settings):
    dm = DataManager(settings, sources=[FakeSource("kcex"), FakeSource("mexc")])
    run(dm.tickers())  # REST snapshot
    rest = dm._rest["MEME_USDT"]
    frame = {"channel": "push.tickers", "_source": "kcex", "data": [
        {"symbol": "MEME_USDT", "lastPrice": rest.open24 * 2.1, "riseFallRate": 0.07, "amount24": 1.0,
         "high24Price": 0.0008, "lower24Price": 0.0002881}]}
    run(dm._on_ws(frame))
    t = dm.live["MEME_USDT"]
    assert abs(t.change_pct - 110.0) < 1e-6        # not +7 (UTC+8 day)
    assert t.funding_rate == rest.funding_rate     # carried over (WS frame has none)
    assert t.open_interest == rest.open_interest and t.open_interest_usdt
    assert t.bid and t.ask


def test_merge_without_base_is_identity():
    t = kx.parse_ticker({"symbol": "X_USDT", "lastPrice": 2, "riseFallRate": 0.1})
    assert _merge_ws_ticker(t, None, None).change_pct == 10.0


class _Data:
    def __init__(self, bars):
        self.bars = bars

    async def klines(self, symbol, tf, limit=1000, start=None, end=None, price_type="last"):
        ks = [k for k in self.bars if start is None or k.t >= start]
        return ks[-limit:], "kcex"


def test_tracker_no_false_breakeven_from_bars_before_tp1(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    t0 = 1_800_000_000
    sig = {"ts": t0 + 1, "symbol": "X_USDT", "side": "LONG", "timeframe": "1m", "strategy": "t", "score": 80,
           "entry": 100.0, "sl": 99.0, "tp1": 101.0, "tp2": 102.0, "rr": 1, "source": "kcex",
           "expires": time.time() + 3600, "meta": {}}
    sig["id"] = store.signal_add(sig)
    bars = [Kline(t=t0, o=100, h=103, l=98, c=100, v=1),          # signal bar: pre-signal range must be ignored
            Kline(t=t0 + 60, o=100, h=100.5, l=99.5, c=100.2, v=1),  # dips below entry BEFORE tp1
            Kline(t=t0 + 120, o=100.2, h=101.2, l=100.1, c=101, v=1)]  # tp1
    svc = SignalService(_Data(bars), store)
    assert run(svc.track()) == []
    row = store.signals(limit=1)[0]
    assert row["hit_tp1"] == 1 and row["status"] == "open" and row["meta"]["tp1_t"] == t0 + 120
    # next tick re-reads all bars: the earlier dip must NOT close it as tp1_be
    assert run(svc.track()) == []
    bars.append(Kline(t=t0 + 180, o=101, h=101.1, l=99.9, c=100, v=1))  # back to entry after tp1
    ev = run(svc.track())
    assert ev and ev[0]["status"] == "tp1_be"


def test_call_tool_ignores_unknown_and_null_args(app):
    from kcex_agent.agent.tools import call_tool
    rows = run(call_tool(app, "top_tickers", {"sort": "gainers", "limit": 3, "min_volume": None, "exchange": "kcex"}))
    assert len(rows) == 3 and rows[0]["symbol"] == "MEME_USDT"
    assert json.dumps(rows)
