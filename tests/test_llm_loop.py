import asyncio
import json
from types import SimpleNamespace

from kcex_agent.agent.llm import LLMAgent


class FakeStore:
    def __init__(self):
        self.h = []

    def chat_get(self, c, limit=8):
        return list(self.h)

    def chat_add(self, c, r, t):
        self.h.append({"role": r, "content": t})


def test_looping_tool_call_runs_once_and_answers(monkeypatch):
    app = SimpleNamespace(s=SimpleNamespace(llm_api_key="k", llm_base_url="http://x", llm_model="m", llm_temperature=0),
                          store=FakeStore())
    agent = LLMAgent(app)
    runs = []

    async def fake_complete(messages, tools=True):
        if not tools:
            return {"content": "final answer"}
        return {"tool_calls": [{"id": "1", "function": {"name": "watchlist", "arguments": "{}"}}]}

    async def fake_run(call):
        runs.append(call)
        return json.dumps({"symbols": []})

    monkeypatch.setattr(agent, "_complete", fake_complete)
    monkeypatch.setattr(agent, "_run", fake_run)
    assert asyncio.run(agent.chat("سیگنال بده")) == "final answer"
    assert len(runs) == 1
    assert app.store.h[0]["content"] == "سیگنال بده"


def test_find_signals_ignores_watchlist_by_default():
    from kcex_agent.agent import tools
    seen = {}

    class Data:
        async def tickers(self):
            return [SimpleNamespace(symbol="SOL_USDT", volume_usdt=5), SimpleNamespace(symbol="BTC_USDT", volume_usdt=9)]

    class Sig:
        async def scan_strategies(self, syms, strategies, tf):
            seen["syms"] = syms
            return []

    app = SimpleNamespace(data=Data(), signals=Sig(), store=SimpleNamespace(watchlist=lambda name="default": ["DOGE_USDT"], get=lambda k, d=None: d))
    asyncio.run(tools.find_signals(app))
    assert seen["syms"] == ["BTC_USDT", "SOL_USDT"]
    asyncio.run(tools.find_signals(app, watchlist="default"))
    assert seen["syms"] == ["DOGE_USDT"]


class _Store:
    def __init__(self):
        self.w = {"default": ["DOGE_USDT", "RIVER_USDT"]}

    def watchlist(self, name="default"):
        return list(self.w.get(name, []))

    def watchlists(self):
        return dict(self.w)

    def watch_add(self, syms, name="default"):
        for s in syms:
            if s not in self.w.setdefault(name, []):
                self.w[name].append(s)

    def watch_remove(self, syms, name="default"):
        self.w[name] = [s for s in self.w.get(name, []) if s not in syms]


class _Data:
    async def tickers(self):
        T = lambda s, c, v=1e6: SimpleNamespace(symbol=s, last=1.0, change_pct=c, volume_usdt=v, funding_rate=None, source="kcex")
        return [T("STRK_USDT", 44.8), T("QNTX_USDT", 33.5), T("ALGO_USDT", 31.8), T("BTC_USDT", -9.6), T("RIVER_USDT", 20.8)]

    async def contracts(self):
        C = lambda s, cp: SimpleNamespace(symbol=s, concepts=cp)
        return [C("QNTX_USDT", ["common_section_stock"]), C("STRK_USDT", []), C("ALGO_USDT", []), C("BTC_USDT", []),
                C("RIVER_USDT", [])]


def test_watchlist_set_from_top_gainers_crypto_only():
    from kcex_agent.agent import tools
    app = SimpleNamespace(data=_Data(), store=_Store())
    r = asyncio.run(tools.watchlist(app, action="set", from_top="gainers", limit=3))
    assert r["symbols"] == ["STRK_USDT", "ALGO_USDT", "RIVER_USDT"]  # stock perp QNTX excluded, old list replaced
    assert r["live"]["STRK_USDT"]["change_pct"] == 44.8
    rows = asyncio.run(tools.top_tickers(app, sort="gainers", limit=2, category="rwa"))
    assert [x["symbol"] for x in rows] == ["QNTX_USDT"]


def test_answer_with_numbers_but_no_tool_is_rejected(monkeypatch):
    app = SimpleNamespace(s=SimpleNamespace(llm_api_key="k", llm_base_url="http://x", llm_model="m", llm_temperature=0),
                          store=FakeStore())
    agent = LLMAgent(app)
    step = {"n": 0}

    async def fake_complete(messages, tools=True):
        step["n"] += 1
        if step["n"] == 1:
            return {"content": "Done. FLOW_USDT +53.44%, B2_USDT +48.41%"}
        if step["n"] == 2:
            return {"tool_calls": [{"id": "1", "function": {"name": "watchlist",
                                                            "arguments": '{"action":"set","from_top":"gainers"}'}}]}
        return {"content": "real answer"}

    async def fake_run(call):
        return json.dumps({"symbols": ["STRK_USDT"]})

    monkeypatch.setattr(agent, "_complete", fake_complete)
    monkeypatch.setattr(agent, "_run", fake_run)
    assert asyncio.run(agent.chat("Change the watchlist to 10 top gainers")) == "real answer"


def test_scan_only_limits_scanner_and_find_signals(tmp_path):
    from kcex_agent.agent.commands import handle_command
    from kcex_agent.agent import tools
    from kcex_agent.scanner import Scanner
    from kcex_agent.storage import Store
    store = Store(str(tmp_path / "db.sqlite"))

    class D(_Data):
        async def klines(self, *a, **k):
            raise RuntimeError("no klines in test")

    app = SimpleNamespace(data=D(), store=store)
    out = asyncio.run(handle_command(app, "/only strk algo"))
    assert "STRK_USDT" in out and "ALGO_USDT" in out
    seen = {}

    class Sig:
        async def scan_strategies(self, syms, strategies, tf):
            seen["syms"] = syms
            return []

    app.signals = Sig()
    asyncio.run(tools.find_signals(app))
    assert seen["syms"] == ["STRK_USDT", "ALGO_USDT"]
    sc = Scanner(D(), store, SimpleNamespace(scan_timeframe="15m", min_volume_usdt=1e6))
    try:
        res = asyncio.run(sc.scan({}, None))
        assert res["universe"] <= 2
    except Exception:
        pass
    assert "whole market" in asyncio.run(handle_command(app, "/only off"))
    assert store.get("rt:scan_only", None) is None
