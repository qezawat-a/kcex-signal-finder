# 1.0.4 (2026-12-03)

**Scan only the coins you choose.** `/only STRK RIVER BTC` limits every scan to those coins: auto-scan
signals, `/scan` presets, scan alarms, `/signals` and the AI agent. `/only wl` = use the watchlist,
`/only off` = whole market again, `/only` shows the current list. The AI agent understands
"only scan X and Y" (settings `scan_only`).

# Fixes in 1.0.3 (2026-12-03)

1. **AI agent invented numbers and said "Done" without doing anything** (watchlist "top gainers" came back
   with FLOW +53%, B2 +48%, BTC 87,819 while KCEX showed STRK +46%, ALGO +32%, BTC ~53,800). The prompt's
   sample line "RIVER 1.1094 +44.1%" was being copied; it is now a placeholder. If the model answers with
   prices/% or "done" without calling any tool, it is sent back once to call the tool. New rules: every number
   must come from a tool in the same turn.
2. **Watchlist from the live market, picked by the server:** `watchlist` tool action `set` / `clear` and
   `from_top=gainers|losers|volume|...` + `limit`. Command: `/watch top gainers 10`, `/watch set BTC ETH`, `/watch clear`.
3. **Cryptocurrency vs RWA like the KCEX app:** gainers/losers default to crypto perps only; stock/ETF/commodity
   perps (QNTX, IONQ, MINIMAX...) are `category=rwa`. `/top gainers 10 rwa`, `/top gainers 10 all`.

# Fixes in 1.0.2 (2026-12-03)

1. **AI agent ignored the request and kept re-checking its own watchlist.** `find_signals` with no
   coins fell back to the watchlist, and the model looped on the same tool calls. Now: no coins =
   top-volume KCEX perps (whole market); the watchlist is used only when asked (`watchlist` arg,
   `/signals wl`). Identical repeat tool calls are not re-run and the model is told to answer.
   The system prompt says: do exactly the latest request, no watchlist/summary unless asked,
   use the named coins, max 4 tool calls. (`agent/llm.py`, `agent/tools.py`, `agent/commands.py`)
   Tip: send `/reset` once to clear old chat memory.

# Fixes in 1.0.1 (2026-12-03)

1. **24h % change was wrong (main bug: MEME +108% missing from the gainers list).**
   `riseFallRate` from KCEX is the change since the UTC+8 day open (00:00 Beijing = 19:30 Tehran),
   not a 24h change. The rolling 24h figure the KCEX app shows is `riseFallRatesOfTimezone[0]`.
   Example on 2026-12-03: MEME_USDT riseFallRate +7%, rolling 24h +106% (app: +108.5%).
   Fixed in `data/kcex.py` (`rolling_change_rate`, `Ticker.open24`). Affects /top, /price,
   scanner gainers/losers/top_movers, change alarms, the daily summary, widgets and the AI agent.
2. **WebSocket tickers dropped funding, OI and bid/ask, and switched back to the UTC+8 change.**
   The `push.tickers` frame has none of those fields. WS ticks are now merged onto the last REST
   snapshot (refreshed every 60 s) and priced against the 24h-ago open (`data/manager.py`).
3. **Signal tracker closed almost every signal as TP1_BE (+0.50R).** Each tick re-reads all bars
   from the start; once TP1 was touched, an earlier dip below entry (even inside the bar the
   signal was issued in, before the signal) closed it at break-even. Now the break-even stop only
   applies after the TP1 bar (saved in `meta.tp1_t`), and pre-signal bar ranges are ignored
   (the rest of that bar is checked with 1m candles). (`signals.py`)
4. **Auto-scan could push a signal opposite to the scanner's bias** (e.g. LONG with bearish tags).
   The signal side must now match the scan bias. (`engine.py`)
5. **AI agent said it "couldn't run top_tickers" and repeated old numbers.** Extra/null tool
   arguments from the LLM raised TypeError. `call_tool` now drops unknown keys and nulls; the
   system prompt forbids reusing numbers from earlier messages, gives the current time, asks for
   plain text; the step limit now returns an answer instead of nothing. (`agent/tools.py`, `agent/llm.py`)
6. **Telegram showed literal `**` and `##`.** Markdown is stripped before sending. (`bots/telegram.py`)
7. **`listing` alarm never fired** when the scanner ran first (both shared `mark_seen`). It now keeps
   its own known-symbol set. (`alerts.py`)
8. **`.gitignore` excluded the whole data layer.** `data/` matched `kcex_agent/data/` and the
   Android `.../data/` package, so a clone of your repo (Railway, Termux) crashed with
   ModuleNotFoundError. Now `/data/` (root DB folder only).

Note: the TradingView fallback still reports TradingView's daily-session change, not rolling 24h
(it is only used when KCEX and every fallback venue are unreachable, and is labelled FALLBACK).
The prebuilt APK did not need changes: widgets read the corrected values from the server.
Tests: 97 passed (5 new regression tests in tests/test_bugfixes_2026_12.py).
