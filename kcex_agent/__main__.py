"""Entry point.

    python -m kcex_agent                 # run everything: API + widgets + Telegram/Slack + alarms
    python -m kcex_agent --check         # health check (data sources, config) and exit
    python -m kcex_agent cmd "/scan breakouts"
    python -m kcex_agent repl            # interactive CLI (commands + AI chat)
    python -m kcex_agent backtest BTC ema_cross --tf 1h --days 60
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys
import time

from . import APP_NAME, __version__
from .config import Settings


def _setup_logging(level: str) -> None:
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")


async def run_check(settings: Settings) -> int:
    from .data.manager import DataManager
    from .data.kcex import KcexSource
    from .net import RegionBlocked, SourceError
    ok = True
    print(f"{APP_NAME} v{__version__} - health check")
    print(f"  DB_PATH={settings.db_path}  PORT={settings.port}  API_TOKEN={'set' if settings.api_token else 'NOT SET (API open!)'}")
    print(f"  KCEX_PROXY={'set' if settings.kcex_proxy else '-'}  fallbacks={','.join(settings.fallback_sources)}")
    k = KcexSource(settings.kcex_rest_base, settings.kcex_proxy, settings.http_timeout)
    t0 = time.time()
    try:
        await k.ping()
        t = await k.ticker("BTC_USDT")
        print(f"  [OK]   KCEX REST direct: BTC_USDT {t.last} ({t.change_pct:+.2f}%) {int((time.time() - t0) * 1000)}ms")
        ks = await k.klines("BTC_USDT", "15m", limit=50)
        print(f"  [OK]   KCEX klines: {len(ks)} x 15m")
    except RegionBlocked as e:
        print(f"  [WARN] KCEX REST region-blocked: {e}\n         -> set KCEX_PROXY or run from an allowed region; fallback will be used")
    except SourceError as e:
        print(f"  [WARN] KCEX REST unavailable: {e}")
    dm = DataManager(settings)
    for src in dm.fallbacks:
        try:
            t = await src.ticker("BTC_USDT")
            print(f"  [OK]   fallback {src.name}: BTC_USDT {t.last}")
        except Exception as e:  # noqa: BLE001
            print(f"  [--]   fallback {src.name}: {str(e)[:110]}")
    if dm.tv:
        try:
            tv = await dm.tv.tickers(["BTC_USDT"])
            print(f"  [OK]   TradingView KCEX:BTCUSDT.P quote {tv[0].last if tv else '?'}")
        except Exception as e:  # noqa: BLE001
            print(f"  [--]   TradingView: {str(e)[:110]}")
    try:
        ts = await dm.tickers()
        print(f"  [OK]   data manager: {len(ts)} perpetuals via {ts[0].source if ts else '?'}")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"  [FAIL] no data source works: {e}")
    if settings.kcex_ws_enabled:
        try:
            import websockets  # noqa: F401
            from .data.ws import EdgeWebSocket
            print("  [OK]   websockets installed (KCEX WS enabled)")
        except ImportError:
            print("  [WARN] websockets not installed - REST polling only (pip install websockets)")
    print(f"  LLM: {'configured (' + settings.llm_model + ')' if settings.llm_api_key else 'not configured (commands only)'}")
    print(f"  Telegram: {'on' if settings.telegram_token else 'off'}  Slack: {'on' if (settings.slack_webhook_url or settings.slack_bot_token) else 'off'}")
    from .storage import Store
    try:
        Store(settings.db_path).set("last_check", time.time())
        print("  [OK]   SQLite writable")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"  [FAIL] SQLite: {e}")
    print("RESULT:", "OK" if ok else "FAIL")
    return 0 if ok else 1


async def serve(settings: Settings, no_ws: bool = False) -> None:
    from .agent.llm import LLMAgent
    from .api.routes import Api
    from .bots.slack import SlackBot
    from .bots.telegram import TelegramBot
    from .engine import App
    app = App(settings)
    llm = LLMAgent(app)
    api = Api(app, llm)
    tg = TelegramBot(app, llm)
    sl = SlackBot(app, llm)
    if tg.enabled:
        app.notifier.add_sink("telegram", tg.sink)
    if sl.enabled:
        app.notifier.add_sink("slack", sl.sink)
    await api.start()
    await app.start(ws=not no_ws)
    tasks = [asyncio.create_task(tg.run()), asyncio.create_task(sl.run())]
    st = await app.data.status(probe=True)
    logging.getLogger("kcex").info("%s v%s up - %s", APP_NAME, __version__, st.message)
    if not settings.api_token:
        logging.getLogger("kcex").warning("API_TOKEN not set - API is open. Set API_TOKEN before exposing it.")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    await stop.wait()
    for t in tasks:
        t.cancel()
    await app.stop()
    await api.http.stop()


async def run_cmd(settings: Settings, text: str) -> None:
    from .agent.commands import handle_command
    from .agent.llm import LLMAgent
    from .engine import App
    app = App(settings)
    print(await handle_command(app, text, "cli", LLMAgent(app)))


async def repl(settings: Settings) -> None:
    from .agent.commands import handle_command
    from .agent.llm import LLMAgent
    from .engine import App
    app = App(settings)
    llm = LLMAgent(app)
    print(f"{APP_NAME} CLI - /help for commands, plain text = AI chat, Ctrl+D to exit")
    while True:
        try:
            line = await asyncio.to_thread(input, "kcex> ")
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if line.strip() in ("exit", "quit"):
            return
        print(await handle_command(app, line, "cli", llm))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="kcex_agent", description=f"{APP_NAME} (read-only, no trading)")
    p.add_argument("--check", action="store_true", help="health check and exit")
    p.add_argument("--env", default=".env", help=".env file to load")
    p.add_argument("--log", default="INFO")
    p.add_argument("--no-ws", action="store_true", help="disable KCEX websocket")
    p.add_argument("--port", type=int)
    sub = p.add_subparsers(dest="sub")
    sub.add_parser("serve")
    c = sub.add_parser("cmd")
    c.add_argument("text", nargs="+")
    sub.add_parser("repl")
    b = sub.add_parser("backtest")
    b.add_argument("symbol")
    b.add_argument("strategy")
    b.add_argument("--tf", default=None)
    b.add_argument("--days", type=float, default=30)
    b.add_argument("--mode", default="tp1")
    s = sub.add_parser("scan")
    s.add_argument("preset", nargs="?", default="best_setups")
    s.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    _setup_logging(a.log)
    settings = Settings.from_env(a.env)
    if a.port:
        settings.port = a.port
    if a.check:
        return asyncio.run(run_check(settings))
    if a.sub == "cmd":
        asyncio.run(run_cmd(settings, " ".join(a.text)))
    elif a.sub == "repl":
        asyncio.run(repl(settings))
    elif a.sub == "backtest":
        from .agent.tools import call_tool
        from .engine import App
        r = asyncio.run(call_tool(App(settings), "backtest", {"symbol": a.symbol, "strategy": a.strategy,
                                                              "timeframe": a.tf, "days": a.days, "mode": a.mode}))
        print(r["summary"])
    elif a.sub == "scan":
        from .agent.tools import call_tool
        from .engine import App
        r = asyncio.run(call_tool(App(settings), "scan", {"preset": a.preset}))
        if a.json:
            print(json.dumps(r, indent=1, default=str))
        else:
            print(f"{r['preset']} {r['timeframe']} {r['count']} hits via {r['source']}")
            for h in r["hits"]:
                print(f" {h['symbol']:<16} {h['last']:<12g} {h['change_pct']:+6.2f}% score {h['score']:.0f} {h['bias']} {' '.join(h['tags'][:5])}")
    else:
        try:
            asyncio.run(serve(settings, a.no_ws))
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
