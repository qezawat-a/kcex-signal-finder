# KCEX Signal Finder

A **read-only** crypto-futures scanner, signal and strategy agent for **KCEX USDT-M perpetuals**.
It is modelled on the J-Rock Bitunix agent (Python, Telegram + Slack + CLI + HTTP/WS API, an LLM chat agent with tools,
SQLite), but it **never trades**: no orders, no positions, no account and no API keys. KCEX gives users no API keys
anyway. It only reads public market data.

* **Data:** KCEX public REST is the main source (`www.kcex.com/fapi/v1/contract`, which uses the MEXC contract schema).
  KCEX WS is used where it is reachable. When KCEX is unreachable, the agent switches automatically to MEXC, Gate, OKX,
  Binance or Bybit, plus TradingView's KCEX quotes. Every result that came from a fallback is **labelled FALLBACK**.
  The agent detects a region block and tells you to set `KCEX_PROXY`. See [DATA_SOURCES.md](DATA_SOURCES.md) and
  [PARAMETERS.md](PARAMETERS.md).
* **Runs on:** a PC, a VPS, **Android Termux** (no compiled dependencies: the standard library plus `websockets`),
  Docker, and Railway.

## Features
| Area | What you get |
|---|---|
| Scanner | Scans all ~830 KCEX USDT perpetuals. Ticker filters: volume, % change, funding extremes, OI change, position in the 24h range, new listings. Indicator checks on the top-N symbols: RSI, MACD, EMA cross, Bollinger break/squeeze, Supertrend flip, VWAP reclaim/loss, Ichimoku cloud break, ADX trend, Stoch RSI, RSI divergence, ATR volatility expansion, volume spike, Donchian range breakout, liquidation-style moves. Optional order-book imbalance. 18 presets, plus custom params and DSL conditions. |
| Confluence | Multi-timeframe score (-100..+100) and verdict (default 15m/1h/4h; higher timeframes weigh more). |
| Strategies | 10 built-ins (ema_cross, rsi_reversal, macd_trend, bb_breakout, supertrend_flip, donchian_breakout, vwap_reclaim, ichimoku_breakout, stochrsi_bounce, rsi_divergence), plus 3 **researched presets** (`best_bb_squeeze_st_1h`, `best_supertrend_adx_4h`, `best_supertrend_daily_4h`). These are the only configs that held up out-of-sample and on unseen symbols, with fees included; see [STRATEGY_RESULTS.md](STRATEGY_RESULTS.md). Strategies can carry a **higher-timeframe filter** (`htf`, `htf_long`, `htf_short`) and an exit `mode`. You can add your own with the **rule DSL** or JSON, or describe one in chat. |
| Signals | Suggested entry / SL / TP1 / TP2 / R:R from ATR and swing structure. These are **informational only**. Signals are recorded, and an outcome tracker marks TP1/TP2/SL/expiry with MFE/MAE so it can report accuracy per strategy (paper tracking, no trades). |
| Backtester | Uses historical KCEX klines (paginated). Entry at the next bar's open; if SL and TP fall in the same bar, it counts SL first. Two modes: `tp1` (full exit) or `partial` (50% at TP1, then break-even). Includes fees. Reports trades, winrate, profit factor, expectancy (R), total R, max drawdown (R and %), and long/short split. |
| Alarms | Types: price (>=, <=, cross), fast move (% in a window), 24h change, indicator (DSL), scanner preset, funding, open-interest change, whale trades (WS), strategy triggers, new listings. Each alarm can fire once or repeat with a cooldown. Dedup gate. **Quiet by default** (only alarms you create fire, unless `AUTO_SCAN=true`). Checks run every 15 s by default (`ALERT_INTERVAL`, minimum 5 s); the scan loop can go down to 15 s. |
| Other | Watchlists, daily summary, LLM chat agent with 27 tools, Telegram, Slack, CLI, token-protected HTTP + WebSocket API, `/widget/*` JSON, Android app with home-screen widgets. |

## Quick start (PC / VPS)
```bash
python3 -m pip install -r requirements.txt        # just `websockets` (optional: PySocks for socks5 proxy)
cp .env.example .env                              # set API_TOKEN; optional TELEGRAM_BOT_TOKEN / LLM_API_KEY / KCEX_PROXY
python3 -m kcex_agent --check                     # health check: KCEX reachable? fallbacks? DB?
python3 -m kcex_agent                             # API + widgets + bots + alarms (port 8080)
```
CLI without the server:
```bash
python3 -m kcex_agent cmd "/scan breakouts"
python3 -m kcex_agent cmd "/signal ETH ema_cross 1h force"
python3 -m kcex_agent backtest BTC supertrend_flip --tf 4h --days 180
python3 -m kcex_agent cmd "/scan best_signals"       # researched presets, trigger on last closed bar
python3 -m kcex_agent repl                        # interactive; plain text goes to the AI if LLM_API_KEY is set
```

### Android Termux
```bash
pkg install python git && git clone <your repo> ~/kcex-signal-finder && cd ~/kcex-signal-finder
bash scripts/termux-install.sh && nano .env && termux-wake-lock && python -m kcex_agent
```
The Android widgets can then use `http://127.0.0.1:8080` on the same phone.

### Docker / Railway
```bash
docker build -t kcex-signal-finder . && docker run -p 8080:8080 --env-file .env -v $PWD/data:/app/data kcex-signal-finder
```
Railway: push the repo; `railway.json` builds the Dockerfile. Add a volume at `/app/data` and set `API_TOKEN`
(plus `PORT` if you want; Railway injects it). The server binds `0.0.0.0:$PORT` and `DB_PATH=/app/data/kcex_agent.db`.

## Commands (Telegram, Slack, CLI and `/api/chat`)
```
/price BTC ETH        /top gainers           /scan <preset>        /scanx {"min_abs_change":5,"condition":"rsi(14)<30"}
/ind BTC 1h           /conf BTC 15m,1h,4h    /signal BTC ema_cross 1h [force]      /signals
/bt BTC ema_cross 1h 60                      /strategies           /strategy add my long="..." short="..." tf=1h
/alert BTC > 65000 | eth move 2% 5m | btc 15m rsi(14) < 30 | funding 0.1% | whale 500k | scan breakouts | sol strategy ema_cross 1h | btc oi 5% 60m | listing
/scan best_signals    /alert scan best_signals    /alert btc strategy best_supertrend_adx_4h   (presets use their own timeframe)
/alerts /delalert 3   /watch add BTC SOL     /book BTC  /trades BTC 50000  /funding BTC  /info BTC  /new
/stats  /open  /summary  /status  /set auto_scan on | scan_interval 15 | min_signal_score 75
```
Plain text goes to the LLM agent. It works with any OpenAI-compatible endpoint: OpenRouter, DeepSeek, OpenAI, or a
local model. Set `LLM_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL`. The agent replies in Persian when you write in Persian.

### Strategy / alert DSL
```
rsi(14) < 30 and close > ema(200)
crosses_above(ema(9), ema(21)) and adx(14) > 20
close > bb_upper(20, 2) and volume > 1.5 * vol_sma(20)
supertrend_dir(10, 3) == 1 and shift(supertrend_dir(10, 3), 1) == -1
rsi_div() == 1          change(4) > 3          close > cloud_top() and tenkan() > kijun()
```
Functions: sma ema wma rsi macd macd_signal macd_hist bb_upper bb_mid bb_lower bb_width atr atr_pct supertrend
supertrend_dir vwap tenkan kijun cloud_top cloud_bottom adx plus_di minus_di stochrsi_k stochrsi_d obv donchian_high
donchian_low vol_sma change highest lowest shift crosses_above crosses_below rsi_div macd_div abs min max.
JSON is accepted too: `{"all": ["rsi(14) < 30", {"any": ["close > ema(200)", "adx(14) > 25"]}]}`.

## HTTP / WebSocket API
Send the token with every call, either as `Authorization: Bearer <API_TOKEN>` or as `?token=`. `/health` is open.

| Method | Path | |
|---|---|---|
| GET | `/health`, `/api/status`, `/api/tools` | health, data-source status, tool schemas |
| GET | `/api/price?symbols=BTC,ETH` · `/api/tickers?sort=gainers` · `/api/klines?symbol=&tf=` | market data |
| GET/POST | `/api/scan?preset=breakouts` · `POST {preset, params}` | scanner |
| GET | `/api/indicators?symbol=&tf=` · `/api/confluence?symbol=&tfs=` · `/api/signal?symbol=&strategy=&tf=&force=1` | analysis |
| GET | `/api/signals` · `/api/stats` · `/api/events?since_id=` · `/api/summary` | history |
| GET/POST/DELETE | `/api/alerts` · `/api/alerts/{id}` | alarms (`POST {"text":"BTC > 65000"}`) |
| GET/POST | `/api/watchlist` · `/api/strategies` · `POST /api/backtest` | |
| POST | `/api/chat {"text": "..."}` · `/api/tool/{name}` | chat / any tool |
| WS | `/ws?token=` | pushes `{"type":"event"}` for every alarm; send `{"tool":"scan","args":{...}}` or `{"chat":"/price btc"}` |

### Widget endpoints (compact JSON)
`/widget/prices?symbols=BTC,ETH` · `/widget/coin?symbol=BTC&tf=1h&points=48` (with sparkline values 0..1) ·
`/widget/signals?limit=5` · `/widget/movers?preset=top_movers&limit=6` · `/widget/alerts?since_id=` ·
`/widget/summary` · `/widget/types` · `POST /widget/config`. Every response includes `fb` (fallback?) and `src`.

## Android app and home-screen widgets (`android/`)
This is a Kotlin app built with Jetpack Glance. Its widgets are **resizable** and work like clock widgets. Each widget
has its own **settings screen** (server URL, token, coins, preset, timeframe, rows, title).
* Widget types: **price list**, **single coin** (big price, 24h change and a sparkline that adapts to the widget's
  size), **latest signals**, **scanner movers** (any preset), and **recent alarms**.
* Adding a widget: tap **"＋ Add widget"** in the app (pins it straight onto the home screen), or long-press the home
  screen, open Widgets and pick KCEX Signals. You can add as many as you like, each with different coins or presets.
* Refresh: WorkManager refreshes every 15 min (Android's minimum). Tapping a widget refreshes it at once.
  **Live mode** (a foreground service) refreshes every 10–3600 s, so widgets stay current like a clock.
* Alarm notifications: the app polls `/widget/alerts` and posts a phone notification for each new alarm.
* Build: the GitHub Actions workflow `.github/workflows/android.yml` builds debug and release APKs as an artifact.
  Push the repo to GitHub, open the **Actions** tab, select **Android APK** and download the artifact. To build
  locally: `cd android && gradle assembleDebug` (JDK 17 + Android SDK 34).

**No-code alternatives:** **KWGT** (`$wg("http://HOST:8080/widget/summary?token=T", json, .text)$`) or
**Termux:Widget** (the shortcuts made by `scripts/termux-install.sh`). See `scripts/kwgt-example.md`.

## Tests
```bash
pip install pytest && python -m pytest -q          # offline, uses recorded KCEX fixtures
KCEX_LIVE=1 python -m pytest tests/test_live_smoke.py -q   # live public-data smoke test
```

## Limitations
* KCEX's API is unofficial and undocumented; endpoints can change without notice. Parsers are covered by fixtures.
* There is no public liquidation feed, so liquidation signals are price/volume heuristics.
* Open-interest change needs the agent running: it stores a snapshot every 5 min.
* The KCEX WebSocket refused our US cloud IP (HTTP 403). The MEXC edge WS (same protocol) is then used for whale
  deals and is labelled FALLBACK.
* Android only lets widgets refresh every 15 minutes in the background. For faster updates, use Live mode (it shows
  a persistent notification).
* Signals and backtests are research tools, **not financial advice**.

---

## راهنمای سریع فارسی
**KCEX Signal Finder** یک اسکنر و سیگنال‌یاب فقط-خواندنی برای فیوچرز (USDT-M) صرافی KCEX است. هیچ معامله‌ای انجام نمی‌دهد و به کلید API نیاز ندارد.

۱. نصب: `pip install -r requirements.txt` و بعد `cp .env.example .env`. در فایل `.env` مقدار `API_TOKEN` را تنظیم کنید. اگر می‌خواهید، توکن تلگرام و کلید LLM (مثلاً OpenRouter یا DeepSeek) را هم وارد کنید.
۲. بررسی سلامت: `python -m kcex_agent --check`. اگر KCEX از آی‌پی شما در دسترس نباشد، `KCEX_PROXY=socks5://127.0.0.1:10808` (پروکسی یا VPN خودتان) را تنظیم کنید. تا آن موقع داده از منابع جایگزین می‌آید و کنار هر هشدار برچسب **FALLBACK** دیده می‌شود.
۳. اجرا: `python -m kcex_agent`. در ترموکس: `bash scripts/termux-install.sh` و بعد `termux-wake-lock && python -m kcex_agent`.
۴. دستورات تلگرام: `/scan breakouts`، `/signal BTC ema_cross 1h`، `/alert BTC > 65000`، `/bt ETH supertrend_flip 4h 90`، `/summary`. پیام فارسی معمولی هم برای هوش مصنوعی فرستاده می‌شود.
۵. ویجت اندروید: APK را از بخش Actions گیت‌هاب دانلود و نصب کنید. در برنامه آدرس سرور (مثلاً `http://127.0.0.1:8080` اگر سرور روی همان گوشی در ترموکس اجرا می‌شود) و توکن را وارد کنید. بعد دکمه «＋ Add widget» را بزنید. اندازهٔ ویجت‌ها قابل تغییر است و هر ویجت تنظیمات جداگانه (ارزها، پریست اسکنر، تایم‌فریم) دارد. «Live mode» ویجت‌ها را هر چند ثانیه به‌روز می‌کند.

⚠️ سیگنال‌ها فقط جنبهٔ اطلاعاتی دارند و توصیهٔ مالی نیستند.
