"""Tool registry shared by the LLM agent, chat commands, CLI and HTTP API.
Read-only market tools - there is deliberately no order/position/account tool."""
from __future__ import annotations

import inspect
import time
from typing import Any, Awaitable, Callable

from ..alerts import ALERT_KINDS, parse_alert_text
from ..backtest import run_backtest
from ..dsl import FUNCS_DOC, validate
from ..indicators import Series
from ..scanner import CONDITIONS, PRESETS, confluence, evaluate_series, ScanHit
from ..signals import fmt_price
from ..strategies import BUILTIN, Strategy, get_strategy, list_strategies
from ..symbols import INTERVAL_SECONDS, norm_interval, norm_symbol

TOOLS: dict[str, dict] = {}


def tool(name: str, description: str, params: dict | None = None, required: list[str] | None = None):
    def deco(fn: Callable[..., Awaitable[Any]]):
        TOOLS[name] = {"fn": fn, "schema": {"type": "function", "function": {
            "name": name, "description": description,
            "parameters": {"type": "object", "properties": params or {}, "required": required or []}}}}
        return fn
    return deco


S = {"type": "string"}
N = {"type": "number"}
I = {"type": "integer"}
B = {"type": "boolean"}
SYMS = {"type": "array", "items": {"type": "string"}, "description": "symbols like BTC, ETH_USDT, solusdt"}
TF = {"type": "string", "description": "timeframe 1m 5m 15m 30m 1h 4h 8h 1d 1w"}


def _syms(x: Any) -> list[str]:
    if not x:
        return []
    if isinstance(x, str):
        x = x.replace(" ", ",").split(",")
    return [norm_symbol(s) for s in x if s]


def _label(src: str) -> str:
    return "kcex" if src == "kcex" else f"FALLBACK:{src}"


@tool("market_status", "Data source health: is KCEX reachable directly, region block, which fallback is active.")
async def market_status(app, probe: bool = True):
    st = await app.data.status(probe=probe)
    return {"kcex_direct_ok": st.primary_ok, "region_blocked": st.region_blocked, "active_source": st.active_source,
            "message": st.message, "ws_connected": bool(app.data.ws and app.data.ws.connected),
            "uptime_s": int(time.time() - app.started), "loops": app.loop_stats}


@tool("get_price", "Current price, 24h change, volume, funding, OI for one or more KCEX perpetuals.",
      {"symbols": SYMS}, ["symbols"])
async def get_price(app, symbols):
    out = []
    for s in _syms(symbols):
        try:
            t = await app.data.ticker(s)
            out.append({"symbol": t.symbol, "last": t.last, "change_pct": t.change_pct, "high24": t.high24,
                        "low24": t.low24, "volume_usdt": round(t.volume_usdt), "funding_rate_pct":
                        None if t.funding_rate is None else round(t.funding_rate * 100, 4),
                        "open_interest_usdt": None if t.open_interest_usdt is None else round(t.open_interest_usdt),
                        "mark": t.mark_price, "index": t.index_price, "source": _label(t.source)})
        except Exception as e:  # noqa: BLE001
            out.append({"symbol": s, "error": str(e)[:200]})
    return out


RWA_CONCEPTS = {"common_section_stock", "common_section_etf", "common_section_commodities", "common_section_metals",
                "common_section_hongkongstocks", "common_section_koreastocks"}


async def _rwa_symbols(app) -> set[str]:
    """Stock / ETF / commodity perps (the KCEX app's RWA tab). Everything else is the Cryptocurrency tab."""
    try:
        cs = await app.data.contracts()
    except Exception:  # noqa: BLE001
        return set()
    return {c.symbol for c in cs if RWA_CONCEPTS & set(getattr(c, "concepts", []) or [])}


async def ranked_tickers(app, sort: str = "volume", limit: int = 15, min_volume: float = 0, category: str = "crypto"):
    sort = {"gainer": "gainers", "change": "gainers", "top_gainers": "gainers", "loser": "losers",
            "vol": "volume"}.get(str(sort).lower(), str(sort).lower())
    if sort not in ("volume", "gainers", "losers", "abs_change", "funding_high", "funding_low"):
        sort = "volume"
    category = str(category or "crypto").lower()
    ts = [t for t in await app.data.tickers() if t.volume_usdt >= float(min_volume or 0)]
    if category in ("crypto", "rwa"):
        rwa = await _rwa_symbols(app)
        if rwa:
            ts = [t for t in ts if (t.symbol in rwa) == (category == "rwa")]
    key = {"volume": lambda t: -t.volume_usdt, "gainers": lambda t: -t.change_pct, "losers": lambda t: t.change_pct,
           "abs_change": lambda t: -abs(t.change_pct), "funding_high": lambda t: -(t.funding_rate or 0),
           "funding_low": lambda t: (t.funding_rate or 0)}[sort]
    ts.sort(key=key)
    return ts[: max(1, int(limit or 15))]


@tool("top_tickers", "List KCEX perpetuals sorted by 24h volume / rolling-24h % change (same 24h % as the KCEX app) / funding. "
      "Use sort=gainers for 'top gainers / biggest 24h growth'. category: crypto (default, the app's Cryptocurrency tab), "
      "rwa (stocks/ETF/commodities, the app's RWA tab) or all.",
      {"sort": {"type": "string", "enum": ["volume", "gainers", "losers", "abs_change", "funding_high", "funding_low"]},
       "limit": I, "min_volume": N, "category": {"type": "string", "enum": ["crypto", "rwa", "all"]}})
async def top_tickers(app, sort: str = "volume", limit: int = 15, min_volume: float = 0, category: str = "crypto"):
    ts = await ranked_tickers(app, sort, limit, min_volume, category)
    return [{"symbol": t.symbol, "last": t.last, "change_pct": round(t.change_pct, 2), "volume_usdt": round(t.volume_usdt),
             "funding_pct": None if t.funding_rate is None else round(t.funding_rate * 100, 4), "source": _label(t.source)}
            for t in ts]


@tool("indicators", "Indicator snapshot for a symbol/timeframe: RSI, MACD, EMAs, BB, ATR, ADX, Supertrend, VWAP, Ichimoku, StochRSI, divergence and active condition tags.",
      {"symbol": S, "timeframe": TF}, ["symbol"])
async def indicators(app, symbol, timeframe: str = "15m"):
    tf = norm_interval(timeframe)
    ks, src = await app.data.klines(symbol, tf, limit=400)
    s = Series(ks)
    i = len(s) - 1
    h = ScanHit(symbol=norm_symbol(symbol), score=0, bias="NEUTRAL", last=s.c[i], change_pct=0, volume_usdt=0, funding_rate=None)
    evaluate_series(h, s, i)
    m, sig, hist = s.get("macd", 12, 26, 9)
    up, mid, lo, w = s.get("bb", 20, 2.0)
    t, k, sa, sb = s.get("ichimoku")
    kk, dd = s.get("stochrsi")
    r2 = lambda x: None if x is None else round(x, 6)  # noqa: E731
    return {"symbol": h.symbol, "timeframe": tf, "close": s.c[i], "source": _label(src), "bar_time": s.t[i],
            "rsi14": h.metrics["rsi"], "macd": r2(m[i]), "macd_signal": r2(sig[i]), "macd_hist": r2(hist[i]),
            "ema9": r2(s.get("ema", 9)[i]), "ema21": r2(s.get("ema", 21)[i]), "ema50": r2(s.get("ema", 50)[i]),
            "ema200": r2(s.get("ema", 200)[i]), "bb_upper": r2(up[i]), "bb_mid": r2(mid[i]), "bb_lower": r2(lo[i]),
            "bb_width_pct": r2(w[i]), "atr14": r2(s.get("atr", 14)[i]), "atr_pct": h.metrics["atr_pct"],
            "adx14": h.metrics["adx"], "supertrend_dir": h.metrics["supertrend_dir"], "vwap": r2(s.get("vwap")[i]),
            "tenkan": r2(t[i]), "kijun": r2(k[i]), "cloud_a": r2(sa[i]), "cloud_b": r2(sb[i]),
            "stochrsi_k": r2(kk[i]), "stochrsi_d": r2(dd[i]), "vol_spike": h.metrics["vol_spike"],
            "bias": h.bias, "score": round(h.score, 1), "tags": h.tags}


@tool("klines", "Recent OHLCV candles (compact).", {"symbol": S, "timeframe": TF, "limit": I}, ["symbol"])
async def klines(app, symbol, timeframe: str = "15m", limit: int = 50):
    ks, src = await app.data.klines(symbol, timeframe, limit=min(int(limit), 1000))
    return {"symbol": norm_symbol(symbol), "timeframe": norm_interval(timeframe), "source": _label(src),
            "candles": [[k.t, k.o, k.h, k.l, k.c, k.v] for k in ks]}


@tool("orderbook", "Order book top levels, spread and bid/ask imbalance.", {"symbol": S, "levels": I}, ["symbol"])
async def orderbook(app, symbol, levels: int = 20):
    d = await app.data.depth(symbol, max(int(levels), 20))
    return {"symbol": d.symbol, "source": _label(d.source), "spread_pct": round(d.spread_pct(), 5),
            "imbalance": round(d.imbalance(int(levels)), 3), "best_bid": d.bids[0] if d.bids else None,
            "best_ask": d.asks[0] if d.asks else None, "bids": d.bids[:10], "asks": d.asks[:10]}


@tool("recent_trades", "Recent trades and large (whale) deals for a symbol.", {"symbol": S, "min_usdt": N}, ["symbol"])
async def recent_trades(app, symbol, min_usdt: float = 0):
    trs = await app.data.trades(symbol, 100)
    big = [t for t in trs if t.notional_usdt >= min_usdt]
    buy = sum(t.notional_usdt for t in trs if t.side == "BUY")
    sell = sum(t.notional_usdt for t in trs if t.side == "SELL")
    return {"symbol": norm_symbol(symbol), "count": len(trs), "buy_usdt": round(buy), "sell_usdt": round(sell),
            "large": [{"side": t.side, "price": t.price, "usdt": round(t.notional_usdt), "ts": t.ts} for t in big[:20]]}


@tool("funding", "Funding rate (current, next settlement) and recent history.", {"symbol": S}, ["symbol"])
async def funding(app, symbol):
    f = await app.data.funding(symbol)
    try:
        hist = await app.data.funding_history(symbol, 10)
    except Exception:  # noqa: BLE001
        hist = []
    return {"symbol": norm_symbol(symbol), "rate_pct": round(f.rate * 100, 5), "next_settle_ms": f.next_settle_ms,
            "cycle_hours": f.cycle_hours, "source": _label(f.source),
            "history_pct": [round(h.get("fundingRate", 0) * 100, 5) for h in hist]}


@tool("scan", "Run the market scanner over all KCEX perpetuals. Use a preset and/or params "
      "(min_volume, min_change, max_change, min_abs_change, funding_abs_min, min_funding, max_funding, oi_change_min, "
      "range_pos_min, range_pos_max, min_atr_pct, min_vol_spike, rsi_below, rsi_above, condition (DSL), "
      "require_any/require_all (condition names), strategy (name or list, e.g. best_bb_squeeze_st_1h: hit = strategy "
      "triggered on the last closed bar), timeframe, top, sort_by, include_depth, symbols or watchlist name). "
      "Preset best_signals runs all researched best_* strategies.",
      {"preset": {"type": "string", "enum": list(PRESETS)}, "params": {"type": "object"}})
async def scan(app, preset: str | None = None, params: dict | None = None):
    res = await app.scanner.scan(params or {}, preset)
    res.pop("_objs", None)
    res["source"] = _label(res["source"])
    for h in res["hits"]:
        h["source"] = _label(h["source"])
    return res


@tool("confluence", "Multi-timeframe confluence score (-100..100) and verdict for a symbol.",
      {"symbol": S, "timeframes": {"type": "array", "items": S}}, ["symbol"])
async def confluence_tool(app, symbol, timeframes: list[str] | None = None):
    r = await confluence(app.data, symbol, timeframes or app.s.confluence_timeframes)
    r["source"] = _label(r["source"]) if r["source"] else ""
    return r


@tool("signal", "Evaluate a strategy on a symbol now; returns a signal with suggested entry/SL/TP/R:R (informational). "
      "force=true gives levels in the confluence direction even without a fresh trigger.",
      {"symbol": S, "strategy": S, "timeframe": TF, "force": B, "record": B}, ["symbol"])
async def signal(app, symbol, strategy: str = "ema_cross", timeframe: str | None = None, force: bool = False,
                 record: bool = True):
    r = await app.signals.evaluate(symbol, strategy, timeframe, record=record, force=force)
    if r.get("signal"):
        r["signal"]["source"] = _label(r["signal"]["source"])
    r["source"] = _label(r["source"])
    return r


@tool("find_signals", "Run strategies over symbols and return fresh triggers. With no symbols it scans the TOP-VOLUME "
      "KCEX perpetuals (whole market), NOT the watchlist. Pass watchlist='default' only if the user asks for the watchlist.",
      {"symbols": SYMS, "strategies": {"type": "array", "items": S}, "timeframe": TF, "top": I, "watchlist": S})
async def find_signals(app, symbols=None, strategies=None, timeframe: str | None = None, top: int = 20,
                       watchlist: str | None = None):
    # Before 1.0.2 an empty symbol list fell back to the watchlist, so "find me signals" only ever
    # re-checked the same few watchlist coins.
    syms = _syms(symbols) or (app.store.watchlist(watchlist) if watchlist else []) or list(app.store.get("rt:scan_only", None) or [])
    if not syms:
        ts = sorted(await app.data.tickers(), key=lambda t: -t.volume_usdt)
        syms = [t.symbol for t in ts[: int(top)]]
    res = await app.signals.scan_strategies(syms, strategies, timeframe)
    return [{"text": r["text"], **r["signal"]} for r in res]


@tool("list_strategies", "List built-in and user strategies, plus the DSL function reference.")
async def list_strategies_tool(app):
    return {"strategies": list_strategies(app.store), "dsl_functions": FUNCS_DOC, "scanner_conditions": list(CONDITIONS)}


@tool("save_strategy", "Create/replace a user strategy from DSL conditions (e.g. long='crosses_above(rsi(14),30) and close>ema(200)').",
      {"name": S, "long": S, "short": S, "timeframe": TF, "sl_atr": N, "tp_atr": {"type": "array", "items": N},
       "max_bars": I, "description": S, "htf": TF, "htf_long": S, "htf_short": S,
       "mode": {"type": "string", "enum": ["tp1", "partial"]}}, ["name"])
async def save_strategy(app, name, long: str = "", short: str = "", timeframe: str = "15m", sl_atr: float = 1.5,
                        tp_atr: list[float] | None = None, max_bars: int = 48, description: str = "",
                        htf: str = "", htf_long: str = "", htf_short: str = "", mode: str = "tp1"):
    if name in BUILTIN:
        return {"error": f"{name} is a built-in name; choose another"}
    for e in (long, short, htf_long, htf_short):
        if e and (err := validate(e)):
            return {"error": f"invalid condition: {err}", "expr": e}
    try:
        st = Strategy(name=name, long=long, short=short, timeframe=norm_interval(timeframe), sl_atr=sl_atr,
                      tp_atr=tp_atr or [1.5, 3.0], max_bars=max_bars, description=description,
                      htf=htf or "", htf_long=htf_long, htf_short=htf_short, mode=mode or "tp1")
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}
    app.store.strategy_save(name, st.to_dict(), description)
    return {"saved": st.to_dict()}


@tool("delete_strategy", "Delete a user strategy.", {"name": S}, ["name"])
async def delete_strategy(app, name):
    return {"deleted": app.store.strategy_delete(name)}


@tool("backtest", "Backtest a strategy (built-in name, saved name, or raw DSL long condition) on historical klines. "
      "Returns winrate, profit factor, max drawdown, expectancy.",
      {"symbol": S, "strategy": S, "timeframe": TF, "days": N, "mode": {"type": "string", "enum": ["tp1", "partial"]},
       "risk_pct": N, "fee_pct": N}, ["symbol", "strategy"])
async def backtest(app, symbol, strategy, timeframe: str | None = None, days: float = 30, mode: str | None = None,
                   risk_pct: float = 1.0, fee_pct: float = 0.02):
    st = get_strategy(strategy, app.store)
    tf = norm_interval(timeframe or st.timeframe)
    mode = mode or st.mode
    end = int(time.time())
    warm = st.lookback(INTERVAL_SECONDS[tf]) * INTERVAL_SECONDS[tf]
    start = end - int(float(days) * 86400) - warm
    ks, src = await app.data.klines(symbol, tf, limit=0, start=start, end=end)
    r = run_backtest(ks, st, norm_symbol(symbol), tf, mode=mode, fee_pct=fee_pct, risk_pct=risk_pct, source=_label(src),
                     keep_trades=10)
    d = r.__dict__.copy()
    d["summary"] = r.summary()
    if d["profit_factor"] == float("inf"):
        d["profit_factor"] = "inf"
    return d


@tool("add_alert", "Create an alarm. Either `text` quick syntax ('BTC > 65000', 'eth move 2% 5m', 'btc 15m rsi(14) < 30', "
      "'funding 0.1%', 'whale 500k', 'scan breakouts', 'sol strategy ema_cross 1h', 'btc oi 5% 60m', 'listing') "
      "or kind+symbol+params. symbol may be '*' (all) or 'wl:<watchlist>'. once=false repeats with cooldown seconds.",
      {"text": S, "kind": {"type": "string", "enum": list(ALERT_KINDS)}, "symbol": S, "params": {"type": "object"},
       "once": B, "cooldown": I, "note": S})
async def add_alert(app, text: str | None = None, kind: str | None = None, symbol: str = "*", params: dict | None = None,
                    once: bool | None = None, cooldown: int | None = None, note: str = "", owner: str = ""):
    if text:
        kind, symbol, params = parse_alert_text(text)
    if not kind:
        return {"error": "give text or kind", "kinds": ALERT_KINDS}
    if kind == "indicator" and (err := validate((params or {}).get("condition", ""))):
        return {"error": err}
    if symbol not in ("*",) and not str(symbol).startswith("wl:"):
        symbol = ",".join(norm_symbol(x) for x in str(symbol).split(","))
    default_once = kind in ("price",)
    aid = app.store.alert_add(kind, symbol, params or {}, note, default_once if once is None else once,
                              cooldown if cooldown is not None else app.s.alert_cooldown, owner)
    return {"id": aid, "kind": kind, "symbol": symbol, "params": params, "once": default_once if once is None else once}


@tool("list_alerts", "List alarms.", {"include_inactive": B})
async def list_alerts(app, include_inactive: bool = False):
    return app.store.alerts(active_only=not include_inactive)


@tool("delete_alert", "Delete an alarm by id.", {"id": I}, ["id"])
async def delete_alert(app, id):  # noqa: A002
    return {"deleted": app.store.alert_delete(int(id))}


@tool("watchlist", "Show / add / remove / set (replace) / clear the watchlist. Call ONLY when the user mentions the watchlist. "
      "To fill it from the live market (e.g. 'watchlist = 10 top gainers'), use action=set with from_top=gainers and "
      "limit=10 - the server picks the coins itself; never type coin lists from memory.",
      {"action": {"type": "string", "enum": ["show", "add", "remove", "set", "clear"]}, "symbols": SYMS, "name": S,
       "from_top": {"type": "string", "enum": ["gainers", "losers", "volume", "abs_change", "funding_high", "funding_low"]},
       "limit": I, "category": {"type": "string", "enum": ["crypto", "rwa", "all"]}})
async def watchlist(app, action: str = "show", symbols=None, name: str = "default", from_top: str | None = None,
                    limit: int = 10, category: str = "crypto"):
    syms = _syms(symbols)
    live = {}
    if from_top:
        ts = await ranked_tickers(app, from_top, limit, 0, category)
        syms = [t.symbol for t in ts]
        live = {t.symbol: {"last": t.last, "change_pct": round(t.change_pct, 2), "source": _label(t.source)} for t in ts}
        if action == "show":
            action = "set"
    if action in ("set", "clear"):
        app.store.watch_remove(app.store.watchlist(name), name)
    if action in ("add", "set"):
        app.store.watch_add(syms, name)
    elif action == "remove":
        app.store.watch_remove(syms, name)
    out = {"name": name, "action": action, "symbols": app.store.watchlist(name), "all": app.store.watchlists()}
    if live:
        out["live"] = live
    return out


@tool("signal_stats", "Accuracy of recorded signals (TP/SL outcomes) per strategy.", {"days": N, "strategy": S})
async def signal_stats(app, days: float = 30, strategy: str | None = None):
    return app.signals.stats(strategy, days)


@tool("open_signals", "Recent signals and their status.", {"status": S, "limit": I})
async def open_signals(app, status: str | None = None, limit: int = 20):
    return app.store.signals(status=status, limit=int(limit))


@tool("daily_summary", "Only when the user asks for a summary. Market summary: BTC, gainers, losers, volume, funding extremes, watchlist, signal stats.")
async def daily_summary(app):
    return {"text": await app.daily_summary()}


@tool("contract_info", "Contract specs (contract size, max leverage, fees, listing time, tags).", {"symbol": S}, ["symbol"])
async def contract_info(app, symbol):
    sym = norm_symbol(symbol)
    for c in await app.data.contracts():
        if c.symbol == sym:
            return c.__dict__
    return {"error": f"{sym} not found"}


@tool("new_listings", "Recently listed KCEX perpetuals (flag isNew or created < N days).", {"days": N})
async def new_listings(app, days: float = 7):
    now = time.time() * 1000
    cs = [c for c in await app.data.contracts() if c.symbol.endswith("_USDT") and not c.hidden and
          (c.is_new or (c.created_ms and now - c.created_ms < days * 86400_000))]
    cs.sort(key=lambda c: -c.created_ms)
    return [{"symbol": c.symbol, "created_ms": c.created_ms, "is_new": c.is_new, "max_leverage": c.max_leverage,
             "source": c.source} for c in cs[:50]]


@tool("settings", "Show or change runtime settings: auto_scan (bool), scan_interval (s, >=15), min_signal_score (0-100), "
      "daily_summary_hour (-1 off), scan_only (list of coins: every scan/auto-scan/signal search checks ONLY these; "
      "'off' or [] = whole market; 'watchlist' = current watchlist). Use scan_only when the user says 'only scan X, Y'.",
      {"set": {"type": "object"}})
async def settings_tool(app, set: dict | None = None):  # noqa: A002
    allowed = {"auto_scan": bool, "scan_interval": int, "min_signal_score": float, "daily_summary_hour": int}
    set = dict(set or {})  # noqa: A001
    if "scan_only" in set:
        set_scan_only(app, set.pop("scan_only"))
    for k, v in set.items():
        if k in allowed:
            v = allowed[k](v if not isinstance(v, str) or allowed[k] is not bool else v.lower() in ("1", "true", "on", "yes"))
            if k == "scan_interval":
                v = max(15, v)
            app.set_runtime(k, v)
    out = {k: app.runtime(k, getattr(app.s, k)) for k in allowed}
    out["scan_only"] = app.store.get("rt:scan_only", None) or "off (whole market)"
    return out


def set_scan_only(app, value) -> list[str]:
    if isinstance(value, str) and value.strip().lower() in ("", "off", "none", "all", "clear", "false", "0"):
        syms: list[str] = []
    elif isinstance(value, str) and value.strip().lower() in ("watchlist", "wl"):
        syms = app.store.watchlist()
    else:
        syms = _syms(value)
    app.store.set("rt:scan_only", syms or None)
    return syms


@tool("explain_dsl", "Validate a DSL condition and show the reference.", {"expr": S})
async def explain_dsl(app, expr: str = ""):
    return {"valid": not validate(expr) if expr else None, "error": validate(expr) if expr else None, "functions": FUNCS_DOC}


async def call_tool(app, name: str, args: dict | None = None) -> Any:
    if name not in TOOLS:
        raise KeyError(f"unknown tool {name}")
    fn = TOOLS[name]["fn"]
    args = dict(args or {})
    # LLMs often add keys the function does not take (or send null for optional ones); passing
    # them through raised TypeError, the model got {"error": ...} and told the user it "could not
    # run the tool" - then answered from stale chat history instead of live data.
    sig = inspect.signature(fn)
    if not any(p.kind is p.VAR_KEYWORD for p in sig.parameters.values()):
        args = {k: v for k, v in args.items() if k in sig.parameters and k != "app"}
    args = {k: v for k, v in args.items()
            if not (v is None and sig.parameters.get(k) is not None
                    and sig.parameters[k].default is not inspect.Parameter.empty)}
    return await fn(app, **args)


def tool_schemas() -> list[dict]:
    return [t["schema"] for t in TOOLS.values()]
