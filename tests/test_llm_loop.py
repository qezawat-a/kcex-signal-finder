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

    app = SimpleNamespace(data=Data(), signals=Sig(), store=SimpleNamespace(watchlist=lambda name="default": ["DOGE_USDT"]))
    asyncio.run(tools.find_signals(app))
    assert seen["syms"] == ["BTC_USDT", "SOL_USDT"]
    asyncio.run(tools.find_signals(app, watchlist="default"))
    assert seen["syms"] == ["DOGE_USDT"]
