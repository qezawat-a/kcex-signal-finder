"""Live public-data smoke test. Runs only with KCEX_LIVE=1 (needs internet)."""
import os

import pytest

from kcex_agent.config import Settings
from kcex_agent.data.kcex import KcexSource
from kcex_agent.data.manager import DataManager
from kcex_agent.net import RegionBlocked
from conftest import run

pytestmark = pytest.mark.skipif(os.environ.get("KCEX_LIVE") != "1", reason="set KCEX_LIVE=1 for live tests")


def test_kcex_direct_endpoints():
    k = KcexSource(proxy=os.environ.get("KCEX_PROXY", ""))
    try:
        assert run(k.ping()) > 0
    except RegionBlocked as e:
        pytest.skip(f"KCEX region-blocked from here: {e}")
    t = run(k.ticker("BTC_USDT"))
    assert t.last > 0 and t.source == "kcex"
    assert len(run(k.tickers())) > 100
    assert len(run(k.klines("ETH_USDT", "1h", limit=100))) >= 90
    d = run(k.depth("BTC_USDT", 20))
    assert d.bids and d.asks
    assert run(k.trades("BTC_USDT", 20))
    assert run(k.funding("BTC_USDT")).cycle_hours > 0
    assert len(run(k.contracts())) > 100


def test_manager_any_source():
    dm = DataManager(Settings.from_env(None))
    ts = run(dm.tickers())
    assert len(ts) > 50
    ks, src = run(dm.klines("BTC_USDT", "15m", limit=200))
    assert len(ks) >= 150
