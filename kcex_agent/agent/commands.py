"""Slash-command interface (works without any LLM). Shared by Telegram, Slack, CLI and /api/chat."""
from __future__ import annotations

import json
import shlex
from typing import Any

from ..scanner import PRESETS
from ..signals import fmt_price
from ..strategies import BUILTIN
from .tools import call_tool

HELP = """KCEX Signal Finder - read-only futures scanner (no trading)
/price BTC ETH            price, 24h %, funding, OI
/top [volume|gainers|losers|funding_high|funding_low] [N] [crypto|rwa|all]
/scan <preset>            presets: {presets}
/scanx <json params>      custom scan, e.g. /scanx {{"min_abs_change":5,"condition":"rsi(14)<30"}}
/ind BTC 1h               indicator snapshot
/conf BTC [15m,1h,4h]     multi-timeframe confluence
/signal BTC [strategy] [tf] [force]
/signals [BTC ETH | wl]   strategies on given coins, else top volume (wl = watchlist)
/bt BTC <strategy|"DSL"> [tf] [days]   backtest
/strategies               list strategies & DSL
/strategy add <name> long="..." short="..." [tf=15m]
/alert BTC > 65000 | eth move 2% 5m | btc 15m rsi(14) < 30 | funding 0.1% | whale 500k | scan breakouts | listing
/alerts  /delalert <id>
/only BTC ETH SOL         scan ONLY these coins (auto-scan, /scan, alarms, AI) · /only wl · /only off
/watch [add|remove|set] BTC ETH | /watch top gainers 10 | /watch clear
/book BTC   /trades BTC [min_usdt]   /funding BTC   /info BTC   /new
/stats [days]   /open   /summary   /status
/set auto_scan on | scan_interval 15 | min_signal_score 75 | daily_summary_hour 9
Anything else -> AI chat (if LLM configured)."""


def _fmt(obj: Any) -> str:
    if isinstance(obj, str):
        return obj
    return json.dumps(obj, indent=1, default=str, ensure_ascii=False)[:3800]


def _src(s: str) -> str:
    return "" if s in ("kcex", None, "") else f" [{s}]"


async def handle_command(app, text: str, chat_id: str = "default", llm=None) -> str:
    text = (text or "").strip()
    if not text:
        return "send /help"
    if not text.startswith("/"):
        if llm is not None and llm.enabled:
            return await llm.chat(text, chat_id)
        return "LLM not configured - use commands. " + HELP.splitlines()[0] + "\nSend /help"
    head, _, rest = text.partition(" ")
    cmd = head[1:].split("@")[0].lower()
    try:
        args = shlex.split(rest)
    except ValueError:
        args = rest.split()
    try:
        return await _dispatch(app, cmd, args, rest.strip(), chat_id)
    except Exception as e:  # noqa: BLE001
        return f"⚠️ {type(e).__name__}: {e}"


async def _dispatch(app, cmd: str, a: list[str], rest: str, chat_id: str) -> str:
    if cmd in ("help", "start"):
        return HELP.format(presets=", ".join(PRESETS))
    if cmd == "price":
        rows = await call_tool(app, "get_price", {"symbols": a or ["BTC", "ETH"]})
        return "\n".join(r.get("error") and f"{r['symbol']}: {r['error']}" or
                         f"{r['symbol']} {fmt_price(r['last'])} ({r['change_pct']:+.2f}%) vol ${r['volume_usdt'] / 1e6:.1f}M"
                         + (f" fund {r['funding_rate_pct']:+.4f}%" if r.get('funding_rate_pct') is not None else "")
                         + _src(r['source']) for r in rows)
    if cmd == "top":
        cat = next((x for x in a if x in ("crypto", "rwa", "all")), "crypto")
        rest_a = [x for x in a if x not in ("crypto", "rwa", "all")]
        n = next((int(x) for x in rest_a if x.isdigit()), 15)
        srt = next((x for x in rest_a if not x.isdigit()), "volume")
        rows = await call_tool(app, "top_tickers", {"sort": srt, "limit": n, "category": cat})
        return "\n".join(f"{i + 1}. {r['symbol']} {fmt_price(r['last'])} ({r['change_pct']:+.2f}%) ${r['volume_usdt'] / 1e6:.1f}M"
                         + (f" f {r['funding_pct']:+.3f}%" if r['funding_pct'] is not None else "") for i, r in enumerate(rows)) \
            + (_src(rows[0]["source"]) if rows else "")
    if cmd in ("scan", "scanx"):
        if cmd == "scanx":
            res = await app.scanner.scan(json.loads(rest or "{}"))
        else:
            res = await app.scanner.scan({}, a[0] if a else "best_setups")
        head = f"🔎 {res['preset'] or 'custom'} {res['timeframe']} · {res['count']}/{res['universe']} · {res['elapsed_s']}s" + \
               (f" · FALLBACK:{res['source']}" if res["fallback"] else "")
        return head + "\n" + ("\n".join(h.line() for h in res["_objs"][:15]) or "no matches")
    if cmd == "ind":
        r = await call_tool(app, "indicators", {"symbol": a[0] if a else "BTC", "timeframe": a[1] if len(a) > 1 else "15m"})
        return (f"{r['symbol']} {r['timeframe']} close {fmt_price(r['close'])}{_src(r['source'])}\n"
                f"RSI {r['rsi14']} | MACD h {r['macd_hist']} | ADX {r['adx14']} | ST {r['supertrend_dir']} | ATR% {r['atr_pct']}\n"
                f"EMA9/21/50/200 {fmt_price(r['ema9'])}/{fmt_price(r['ema21'])}/{fmt_price(r['ema50'])}/{fmt_price(r['ema200'])}\n"
                f"BB {fmt_price(r['bb_lower'])}-{fmt_price(r['bb_upper'])} (w {r['bb_width_pct'] and round(r['bb_width_pct'], 2)}%) | VWAP {fmt_price(r['vwap'])}\n"
                f"StochRSI {r['stochrsi_k'] and round(r['stochrsi_k'], 1)}/{r['stochrsi_d'] and round(r['stochrsi_d'], 1)} | vol x{r['vol_spike']}\n"
                f"Bias {r['bias']} score {r['score']} · {' '.join(r['tags'])}")
    if cmd == "conf":
        tfs = a[1].split(",") if len(a) > 1 else None
        r = await call_tool(app, "confluence", {"symbol": a[0] if a else "BTC", "timeframes": tfs})
        lines = [f"{r['symbol']} confluence {r['score']:+.0f} → {r['verdict']} (aligned {r['aligned']}){_src(r['source'])}"]
        for tf, v in r["timeframes"].items():
            lines.append(f" {tf}: {v['score']:+.0f} RSI {v['rsi']} ST {v['supertrend']} {' '.join(v['tags'][:5])}")
        return "\n".join(lines)
    if cmd == "signal":
        force = "force" in a
        a = [x for x in a if x != "force"]
        r = await call_tool(app, "signal", {"symbol": a[0] if a else "BTC", "strategy": a[1] if len(a) > 1 else "ema_cross",
                                            "timeframe": a[2] if len(a) > 2 else None, "force": force})
        return r.get("text") or f"No fresh {r['strategy']} trigger on {r['symbol']} {r['timeframe']} (close {fmt_price(r['close'])}). Add 'force' for levels anyway."
    if cmd == "signals":
        if a and a[0].lower() in ("wl", "watch", "watchlist"):
            rows = await call_tool(app, "find_signals", {"watchlist": a[1] if len(a) > 1 else "default"})
        else:
            rows = await call_tool(app, "find_signals", {"symbols": a or None})
        return "\n\n".join(r["text"] for r in rows) or "no fresh triggers"
    if cmd == "bt":
        if len(a) < 2:
            return "usage: /bt BTC ema_cross 1h 30"
        r = await call_tool(app, "backtest", {"symbol": a[0], "strategy": a[1], "timeframe": a[2] if len(a) > 2 else None,
                                              "days": float(a[3]) if len(a) > 3 else 30})
        return r["summary"]
    if cmd == "strategies":
        r = await call_tool(app, "list_strategies")
        return "\n".join(f"• {s['name']}{'' if s['builtin'] else ' (user)'}: {s.get('description', '')}" for s in r["strategies"]) + \
            "\nDSL: " + ", ".join(r["dsl_functions"].keys())
    if cmd == "strategy":
        if a and a[0] == "add" and len(a) >= 2:
            kv = dict(x.split("=", 1) for x in a[2:] if "=" in x)
            r = await call_tool(app, "save_strategy", {"name": a[1], "long": kv.get("long", ""), "short": kv.get("short", ""),
                                                       "timeframe": kv.get("tf", kv.get("timeframe", "15m"))})
            return _fmt(r)
        if a and a[0] in ("del", "delete") and len(a) > 1:
            return _fmt(await call_tool(app, "delete_strategy", {"name": a[1]}))
        return 'usage: /strategy add mystrat long="rsi(14)<30 and close>ema(200)" short="rsi(14)>70" tf=1h'
    if cmd == "alert":
        r = await call_tool(app, "add_alert", {"text": rest, "owner": chat_id})
        return f"✅ alert #{r['id']} {r['kind']} {r['symbol']} {json.dumps(r['params'])}" if "id" in r else _fmt(r)
    if cmd == "alerts":
        rows = await call_tool(app, "list_alerts")
        return "\n".join(f"#{r['id']} {r['kind']} {r['symbol']} {json.dumps(r['params'])} {'once' if r['once'] else 'repeat'}"
                         for r in rows) or "no active alerts"
    if cmd == "delalert":
        return _fmt(await call_tool(app, "delete_alert", {"id": int(a[0])}))
    if cmd == "only":  # /only BTC ETH SOL | /only wl | /only off | /only
        from .tools import set_scan_only
        if a:
            syms = set_scan_only(app, a[0] if len(a) == 1 and a[0].lower() in ("off", "all", "wl", "watchlist", "clear") else a)
            return ("🎯 scan only: " + ", ".join(syms)) if syms else "🌐 scanning the whole market again"
        cur = app.store.get("rt:scan_only", None)
        return ("🎯 scan only: " + ", ".join(cur)) if cur else "🌐 whole market (set with /only BTC ETH)"
    if cmd == "watch":
        if a and a[0] == "top":  # /watch top gainers 10 [crypto|rwa|all]
            cat = next((x for x in a if x in ("crypto", "rwa", "all")), "crypto")
            n = next((int(x) for x in a if x.isdigit()), 10)
            srt = next((x for x in a[1:] if not x.isdigit() and x not in ("crypto", "rwa", "all")), "gainers")
            r = await call_tool(app, "watchlist", {"action": "set", "from_top": srt, "limit": n, "category": cat})
            live = r.get("live", {})
            return "👀 watchlist = top " + f"{n} {srt}:\n" + "\n".join(
                f"{s_} {fmt_price(live[s_]['last'])} ({live[s_]['change_pct']:+.2f}%)" if s_ in live else s_ for s_ in r["symbols"])
        if a and a[0] in ("add", "remove", "set"):
            r = await call_tool(app, "watchlist", {"action": a[0], "symbols": a[1:]})
        elif a and a[0] == "clear":
            r = await call_tool(app, "watchlist", {"action": "clear"})
        else:
            r = await call_tool(app, "watchlist", {"action": "show"})
        return "👀 " + (", ".join(r["symbols"]) or "(empty)")
    if cmd == "book":
        r = await call_tool(app, "orderbook", {"symbol": a[0] if a else "BTC"})
        return f"{r['symbol']} bid {r['best_bid']} ask {r['best_ask']} spread {r['spread_pct']}% imbalance {r['imbalance']:+.2f}{_src(r['source'])}"
    if cmd == "trades":
        r = await call_tool(app, "recent_trades", {"symbol": a[0] if a else "BTC", "min_usdt": float(a[1]) if len(a) > 1 else 50000})
        return f"{r['symbol']} last {r['count']} trades buy ${r['buy_usdt']:,} / sell ${r['sell_usdt']:,}\n" + \
            "\n".join(f" {x['side']} ${x['usdt']:,} @ {fmt_price(x['price'])}" for x in r["large"][:10])
    if cmd == "funding":
        r = await call_tool(app, "funding", {"symbol": a[0] if a else "BTC"})
        return f"{r['symbol']} funding {r['rate_pct']:+.4f}% / {r['cycle_hours']}h, history {r['history_pct'][:6]}{_src(r['source'])}"
    if cmd == "info":
        return _fmt(await call_tool(app, "contract_info", {"symbol": a[0] if a else "BTC"}))
    if cmd == "new":
        rows = await call_tool(app, "new_listings", {})
        return "🆕 " + (", ".join(r["symbol"] for r in rows) or "none")
    if cmd == "stats":
        return _fmt(await call_tool(app, "signal_stats", {"days": float(a[0]) if a else 30}))
    if cmd == "open":
        rows = await call_tool(app, "open_signals", {"limit": 15})
        return "\n".join(f"#{r['id']} {r['symbol']} {r['side']} {r['strategy']} {r['status']} entry {fmt_price(r['entry'])}"
                         + (f" R {r['result_r']:+.2f}" if r['result_r'] is not None else "") for r in rows) or "no signals"
    if cmd == "summary":
        return (await call_tool(app, "daily_summary"))["text"]
    if cmd == "status":
        r = await call_tool(app, "market_status")
        return f"KCEX direct: {'OK' if r['kcex_direct_ok'] else 'NO'} · active: {r['active_source']} · WS {'on' if r['ws_connected'] else 'off'}\n{r['message']}"
    if cmd == "set":
        if len(a) >= 2:
            r = await call_tool(app, "settings", {"set": {a[0]: a[1]}})
        else:
            r = await call_tool(app, "settings", {})
        return _fmt(r)
    if cmd in ("reset", "clear"):
        app.store.chat_clear(chat_id)
        return "chat memory cleared"
    if cmd in ("strategy_list",):
        return ", ".join(BUILTIN)
    return f"unknown command /{cmd} - send /help"
