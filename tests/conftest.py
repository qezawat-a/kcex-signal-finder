import asyncio
import json
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FIX = Path(__file__).parent / "fixtures"

from kcex_agent.config import Settings  # noqa: E402
from kcex_agent.data import kcex as kx  # noqa: E402
from kcex_agent.data.models import Kline  # noqa: E402
from kcex_agent.net import RegionBlocked, SourceError  # noqa: E402


def load(name):
    return json.loads((FIX / name).read_text())


def synthetic_klines(n=600, start=1_700_000_000, step=900, seed=1):
    """Deterministic trending + oscillating series with volume spikes."""
    ks = []
    price = 100.0
    for i in range(n):
        drift = 0.05 * math.sin(i / 40.0) + 0.01
        wave = 1.5 * math.sin(i / 7.0)
        o = price
        c = max(1.0, price + drift + wave * 0.3)
        h = max(o, c) + 0.4 + 0.2 * abs(math.sin(i))
        l = min(o, c) - 0.4 - 0.2 * abs(math.cos(i))
        v = 1000 + 300 * abs(math.sin(i / 3.0)) + (5000 if i % 97 == 0 else 0)
        ks.append(Kline(t=start + i * step, o=o, h=h, l=l, c=c, v=v, q=v * c))
        price = c
    return ks


class FakeSource:
    """Offline source fed from recorded KCEX fixtures."""
    is_fallback = False

    def __init__(self, name="kcex", fail=None):
        self.name = name
        self.fail = fail
        self.calls = 0
        self._sizes = {c.symbol: c.contract_size for c in kx.parse_contracts_v2(load("kcex_detailv2.json"))}

    def _maybe_fail(self):
        self.calls += 1
        if self.fail == "blocked":
            raise RegionBlocked(f"{self.name}: blocked (HTTP 403: 'temporarily unavailable for maintenance')")
        if self.fail == "down":
            raise SourceError(f"{self.name}: network error timed out")

    async def ping(self):
        self._maybe_fail()
        return 1

    async def tickers(self):
        self._maybe_fail()
        ts = kx.parse_tickers(load("kcex_ticker_all.json"), self.name, self._sizes)
        return ts

    async def ticker(self, symbol):
        for t in await self.tickers():
            if t.symbol == symbol:
                return t
        raise SourceError("unknown")

    async def klines(self, symbol, interval="15m", limit=300, start=None, end=None, price_type="last"):
        self._maybe_fail()
        if symbol == "BTC_USDT" and interval == "15m":
            ks = kx.parse_klines(load("kcex_kline_btc_min15.json"))
        else:
            ks = synthetic_klines(800, seed=len(symbol))
        if start:
            ks = [k for k in ks if k.t >= start] or ks
        return ks[-limit:] if limit else ks

    async def depth(self, symbol, limit=50):
        self._maybe_fail()
        return kx.parse_depth(load("kcex_depth.json"), symbol, self.name)

    async def trades(self, symbol, limit=100):
        self._maybe_fail()
        return kx.parse_deals(load("kcex_deals.json"), symbol, self._sizes.get(symbol, 1.0), self.name)

    async def funding(self, symbol):
        self._maybe_fail()
        return kx.parse_funding(load("kcex_funding_rate.json"), self.name)

    async def funding_history(self, symbol, page_size=20):
        return load("kcex_funding_history.json")["data"]["resultList"]

    async def contracts(self, force=False):
        self._maybe_fail()
        return kx.parse_contracts_v2(load("kcex_detailv2.json"), self.name)


@pytest.fixture
def settings(tmp_path):
    s = Settings()
    s.db_path = str(tmp_path / "t.db")
    s.api_token = "secret"
    s.min_volume_usdt = 0
    s.scan_top_n = 8
    s.kcex_ws_enabled = False
    return s


@pytest.fixture
def app(settings):
    from kcex_agent.data.manager import DataManager
    from kcex_agent.engine import App
    from kcex_agent.storage import Store
    dm = DataManager(settings, sources=[FakeSource("kcex"), FakeSource("mexc")])
    return App(settings, Store(settings.db_path), dm)


def run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)
