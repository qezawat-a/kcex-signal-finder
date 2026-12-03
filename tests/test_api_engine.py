import asyncio
import base64
import json
import os
import socket
import struct

import pytest

from kcex_agent.agent.commands import handle_command
from kcex_agent.agent.llm import LLMAgent
from kcex_agent.agent.tools import TOOLS, call_tool
from kcex_agent.api.httpserver import Request
from kcex_agent.api.routes import Api
from conftest import run


def req(method, path, query=None, body=None, token="secret"):
    h = {"authorization": f"Bearer {token}"} if token else {}
    return Request(method, path, query or {}, h, json.dumps(body).encode() if body is not None else b"")


@pytest.fixture
def api(app):
    return Api(app, LLMAgent(app))


def call(api, *a, **kw):
    return run(api.http.handle_request(req(*a, **kw)))


def test_health_and_auth(api):
    r = call(api, "GET", "/health", token=None)
    assert r.status == 200 and r.body["ok"] and r.body["auth"]
    assert call(api, "GET", "/api/price", {"symbols": "BTC"}, token=None).status == 401
    assert call(api, "GET", "/api/price", {"symbols": "BTC"}, token="wrong").status == 401
    r = call(api, "GET", "/api/price", {"symbols": "BTC,ETH"})
    assert r.status == 200 and r.body[0]["symbol"] == "BTC_USDT" and r.body[0]["source"] == "kcex"
    q = run(api.http.handle_request(Request("GET", "/api/price", {"symbols": "BTC", "token": "secret"}, {})))
    assert q.status == 200
    assert call(api, "GET", "/nope").status == 404
    assert call(api, "DELETE", "/health").status == 405


def test_widget_endpoints(api):
    r = call(api, "GET", "/widget/prices", {"symbols": "BTC,ETH,NOPE"})
    assert r.status == 200 and r.body["items"][0]["s"] == "BTC" and r.body["fb"] is False
    assert r.body["items"][2].get("err")
    r = call(api, "GET", "/widget/coin", {"symbol": "BTC", "tf": "15m", "points": 30})
    assert len(r.body["spark"]) == 30 and all(0 <= x <= 1 for x in r.body["spark"]) and r.body["p"]
    r = call(api, "GET", "/widget/movers", {"preset": "top_movers", "limit": 4})
    assert r.status == 200 and len(r.body["items"]) <= 4
    r = call(api, "GET", "/widget/types")
    assert "coin" in r.body["types"] and "breakouts" in r.body["presets"]
    r = call(api, "POST", "/widget/config", body={"id": "w1", "type": "coin", "config": {"symbol": "ETH"}})
    assert r.body["saved"][0]["id"] == "w1"
    assert call(api, "POST", "/widget/config", body={"type": "bad"}).status == 400
    r = call(api, "GET", "/widget/summary")
    assert "BTC" in r.body["text"]
    r = call(api, "GET", "/widget/signals")
    assert r.status == 200 and "items" in r.body
    r = call(api, "GET", "/widget/alerts")
    assert r.status == 200


def test_alert_crud_and_events(api, app):
    r = call(api, "POST", "/api/alerts", body={"text": "BTC > 1"})
    assert r.status == 201
    aid = r.body["id"]
    assert any(a["id"] == aid for a in call(api, "GET", "/api/alerts").body)
    fires = run(app.alerts.check_all())
    for f in fires:
        run(app.notifier.fire(f))
    ev = call(api, "GET", "/api/events").body
    assert ev and "BTC_USDT" in ev[0]["title"]
    w = call(api, "GET", "/widget/alerts", {"since_id": 0}).body
    assert w["last_id"] == ev[0]["id"]
    assert call(api, "POST", "/api/alerts", body={"text": "gibberish!!"}).status == 400


def test_scan_signal_backtest_endpoints(api):
    r = call(api, "POST", "/api/scan", body={"preset": "best_setups", "params": {"min_score": 0, "top": 5}})
    assert r.status == 200 and r.body["timeframe"] == "15m" and len(r.body["hits"]) <= 5
    r = call(api, "GET", "/api/scan", {"preset": "volume_spike", "top": "3"})
    assert r.status == 200
    r = call(api, "GET", "/api/signal", {"symbol": "ETH", "strategy": "ema_cross", "tf": "1h", "force": "1"})
    assert r.body["signal"]["side"] in ("LONG", "SHORT")
    r = call(api, "POST", "/api/backtest", body={"symbol": "BTC", "strategy": "rsi_reversal", "timeframe": "15m", "days": 10})
    assert r.status == 200 and "winrate" in r.body
    r = call(api, "POST", "/api/strategies", body={"name": "s1", "long": "rsi(14) < 30"})
    assert r.body["saved"]["name"] == "s1"
    r = call(api, "POST", "/api/strategies", body={"name": "s2", "long": "rsi(14) <<< 30"})
    assert "error" in r.body
    r = call(api, "POST", "/api/tool/indicators", body={"symbol": "BTC", "timeframe": "15m"})
    assert r.body["result"]["rsi14"] is not None
    assert call(api, "POST", "/api/tool/place_order", body={}).status == 404  # no trading tools exist


def test_chat_without_llm(api):
    r = call(api, "POST", "/api/chat", body={"text": "/price btc"})
    assert "BTC_USDT" in r.body["reply"]
    r = call(api, "POST", "/api/chat", body={"text": "what is btc doing?"})
    assert "LLM not configured" in r.body["reply"]


def test_no_trading_tools_registered():
    banned = ("place_order", "cancel", "position", "trade_execute", "set_leverage", "withdraw", "balance", "account")
    for name in TOOLS:
        assert not any(b in name for b in banned), name


def test_commands(app):
    for cmd in ["/help", "/price btc eth", "/top gainers", "/scan top_movers", "/ind BTC 15m", "/conf ETH 15m,1h",
                "/signal ETH ema_cross 1h force", "/bt BTC ema_cross 15m 5", "/strategies", "/alert eth move 2% 5m",
                "/alerts", "/watch add btc sol", "/watch", "/book BTC", "/trades BTC 0", "/funding BTC", "/info BTC",
                "/new", "/stats", "/open", "/summary", "/status", "/set auto_scan on", "/set scan_interval 5",
                '/strategy add mystrat long="rsi(14) < 30" tf=1h', "/scanx {\"min_abs_change\": 1}"]:
        out = run(handle_command(app, cmd, "t"))
        assert out and not out.startswith("⚠️"), (cmd, out)
    assert app.store.watchlist() == ["BTC_USDT", "SOL_USDT"]
    assert app.runtime("scan_interval", 0) == 15  # clamped to the 15 s minimum
    assert app.runtime("auto_scan", False) is True


def test_signal_tracking_records_outcome(app):
    from conftest import synthetic_klines
    ks = synthetic_klines(800)
    k0 = ks[400]
    # a LONG signal at bar 400 whose stop sits just under that bar -> later bars must hit SL or TP
    sid = app.store.signal_add({"ts": k0.t + 3600, "symbol": "ETH_USDT", "side": "LONG", "timeframe": "1h",
                                "strategy": "test", "score": 50, "entry": k0.c, "sl": k0.c - 0.5, "tp1": k0.c + 50,
                                "tp2": k0.c + 100, "rr": 100, "source": "kcex", "expires": k0.t + 10 ** 9, "meta": {}})
    run(app.signals.track())
    row = app.store.signals(limit=1)[0]
    assert row["id"] == sid and row["status"] == "sl" and row["result_r"] == -1.0
    st = app.signals.stats(days=100000)
    assert st["closed"] == 1 and st["winrate"] == 0.0 and st["by_strategy"]["test"]["closed"] == 1


def test_daily_summary_and_engine_ticks(app):
    txt = run(app.daily_summary())
    assert "BTC" in txt and "Top gainers" in txt
    run(app._snapshot_tick())
    rows = app.store.q("SELECT COUNT(*) AS n FROM oi")
    assert rows[0]["n"] > 0


def test_llm_tool_loop_with_fake_endpoint(app, monkeypatch):
    app.s.llm_api_key = "x"
    agent = LLMAgent(app)
    calls = []

    async def fake_complete(messages, tools=True):
        calls.append(messages)
        if len(calls) == 1:
            return {"content": "", "tool_calls": [{"id": "c1", "type": "function",
                                                   "function": {"name": "get_price", "arguments": '{"symbols":["BTC"]}'}}]}
        assert messages[-1]["role"] == "tool" and "BTC_USDT" in messages[-1]["content"]
        return {"content": "BTC is fine"}
    monkeypatch.setattr(agent, "_complete", fake_complete)
    assert run(agent.chat("price?", "c")) == "BTC is fine"
    assert app.store.chat_get("c")[-1]["content"] == "BTC is fine"


def test_real_socket_http_and_websocket(app):
    """Start the real server on a free port and talk HTTP + WebSocket to it."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    app.s.host, app.s.port = "127.0.0.1", port
    api = Api(app, LLMAgent(app))

    async def scenario():
        await api.start()
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n")
        await w.drain()
        data = await r.read()
        assert b"200 OK" in data and b'"ok": true' in data
        # websocket
        r, w = await asyncio.open_connection("127.0.0.1", port)
        key = base64.b64encode(os.urandom(16)).decode()
        w.write((f"GET /ws?token=secret HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                 f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        await w.drain()
        head = await r.readuntil(b"\r\n\r\n")
        assert b"101" in head

        async def read_frame():
            h = await r.readexactly(2)
            n = h[1] & 0x7F
            if n == 126:
                n = struct.unpack("!H", await r.readexactly(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", await r.readexactly(8))[0]
            return json.loads(await r.readexactly(n))

        def frame(obj):
            payload = json.dumps(obj).encode()
            mask = os.urandom(4)
            hdr = bytes([0x81])
            hdr += bytes([0x80 | len(payload)]) if len(payload) < 126 else bytes([0x80 | 126]) + struct.pack("!H", len(payload))
            return hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

        assert (await read_frame())["type"] == "hello"
        w.write(frame({"id": 1, "tool": "get_price", "args": {"symbols": ["ETH"]}}))
        await w.drain()
        msg = await read_frame()
        assert msg["type"] == "result" and msg["result"][0]["symbol"] == "ETH_USDT"
        await app.notifier.send("test", "hello", "world")
        msg = await read_frame()
        assert msg["type"] == "event" and msg["event"]["title"] == "hello"
        w.close()
        await api.http.stop()
    run(scenario())
