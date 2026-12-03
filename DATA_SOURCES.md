# Data sources - what works (investigated 2026-12-03)

KCEX publishes no official API docs and gives users no API keys. KCEX runs the MEXC contract stack, so its
**public futures market-data API is the MEXC contract API under a different base path**. Everything below is public,
read-only market data. Nothing in this project can place orders or read an account.

## 1. KCEX REST (primary) - WORKS

Base: `https://www.kcex.com/fapi/v1/contract`

| Endpoint | Verified | Notes |
|---|---|---|
| `GET /ping` | yes | `{"success":true,"code":0,"data":<server ms>}` |
| `GET /ticker` | yes | all contracts (839: 829 `_USDT` + 10 `_USDC`) |
| `GET /ticker?symbol=BTC_USDT` | yes | one contract (object, not list) |
| `GET /detail?symbol=BTC_USDT` | yes | full contract spec (MEXC long key names) |
| `GET /detailV2?client=web` | yes | all contracts, abbreviated keys (`cs` = contractSize ...), 1847 rows incl. 1002 hidden/delisted |
| `GET /kline/{symbol}?interval=Min15&start=<s>&end=<s>` | yes | max ~2000 candles per call -> paginated |
| `GET /kline/index_price/{symbol}?...` | yes | index-price candles (vol = 0) |
| `GET /kline/fair_price/{symbol}?...` | assumed (MEXC path) | mark-price candles |
| `GET /depth/{symbol}?limit=N` | yes | `[price, contracts, orderCount]` levels |
| `GET /deals/{symbol}?limit=N` | yes | recent trades `{p,v,T,O,M,t}` |
| `GET /funding_rate/{symbol}` | yes | current rate, min/max, cycle, next settle |
| `GET /funding_rate/history?symbol=&page_num=&page_size=` | yes | paged history |
| `GET /index_price/{symbol}` | yes | |
| `GET /fair_price/{symbol}` | yes | mark price |

Open interest = `holdVol` (contracts) in `/ticker`; OI in USDT = `holdVol x contractSize x lastPrice`.
There is **no public liquidation feed** (neither KCEX nor MEXC), so "liquidation" signals are *liquidation-style moves*
(candle range > 3xATR on > 3x volume) - documented as such.

### Rate limit
`{"success":false,"code":510,"message":"Request frequency limit exceeded for API"}` appears above roughly
20 requests / 2 s per IP. The client throttles to ~7 req/s and retries code 510 with back-off. A per-symbol
API error or a rate limit never marks KCEX "down" - only network errors / geo blocks do.

### Access / blocking findings
* From our US cloud sandbox: **Python (urllib/OpenSSL) requests get HTTP 200**, while `curl` from the *same IP* gets
  HTTP 403 with an HTML "The system is temporarily unavailable for maintenance" page (CloudFront). So the block is
  **client-fingerprint based** (TLS/HTTP signature), not purely geographic. That is why the original curl test
  returned HTML.
* The 403 page is the region/bot block signature. `net.detect_block()` recognises it (HTTP 403/451 + the
  `temporarily unavailable for maintenance` / `static.kcex.com/front/maintenance` markers, plus Binance/Bybit/CloudFront
  geo messages) and raises `RegionBlocked` -> data manager switches to fallback, `/health` and `/status` report
  `region_blocked: true` and show how to fix it (`KCEX_PROXY`).
* Alternate hosts tried: `futures.kcex.com`, `contract.kcex.com` (no DNS / connection refused), `api.kcex.com`
  (CloudFront 403 "ERROR"), `www.kcex.co` (no response). Only `www.kcex.com/fapi/v1/contract` works.

## 2. KCEX WebSocket - protocol known, refused from our sandbox IP

URL: `wss://www.kcex.com/fapi/edge` (from the open-source `pycryptoapi` library), MEXC "edge" protocol:

```
{"method":"ping"}                                           -> {"channel":"pong","data":<ms>}
{"method":"sub.tickers","param":{}}                         -> channel push.tickers (all, ~1/s)
{"method":"sub.ticker","param":{"symbol":"BTC_USDT"}}       -> push.ticker
{"method":"sub.deal","param":{"symbol":"BTC_USDT","compress":true}}  -> push.deal [{p,v,T,O,M,t}]
{"method":"sub.depth","param":{"symbol":"BTC_USDT","compress":true}} -> push.depth (incremental)
{"method":"sub.depth.full","param":{"symbol":"BTC_USDT","limit":20}} -> push.depth.full
{"method":"sub.kline","param":{"symbol":"BTC_USDT","interval":"Min15"}} -> push.kline
{"method":"sub.funding.rate","param":{"symbol":"BTC_USDT"}} -> push.funding.rate
```

From the US sandbox the handshake gets **HTTP 403** (every header variant tried). The identical protocol on
`wss://contract.mexc.com/edge` works and was verified live (ticker push received). The agent therefore connects to
KCEX WS first and, on 403, switches to the MEXC edge WS **labelled FALLBACK** (whale-deal alerts say
`[FALLBACK:mexc]`; MEXC WS prices never overwrite working KCEX REST prices). From a phone/PC in a region KCEX
serves, the KCEX WS should connect directly.

## 3. Fallbacks (automatic, labelled in every alert/result)

| Order | Source | What | Reachable from US sandbox |
|---|---|---|---|
| 1 | MEXC contract API `contract.mexc.com/api/v1/contract` | same schema & symbols as KCEX | yes |
| 2 | Gate.io USDT futures | tickers, klines, depth, trades, funding | yes |
| 3 | OKX USDT swaps | tickers(+OI), klines, depth, trades, funding | yes |
| 4 | Binance USDT-M | full | no (HTTP 451 geo) |
| 5 | Bybit linear | full | no (HTTP 403 geo) |
| overlay | **TradingView scanner** `KCEX:<BASE>USDT.P` | real **KCEX** last/change/volume/high/low | yes |

When KCEX REST is blocked, tickers come from TradingView's KCEX feed (so prices are still KCEX's), enriched with
funding/OI from the first working fallback venue, and labelled `tradingview-kcex+<venue>`. Klines/depth/trades/funding
come from the fallback chain. Order is configurable with `FALLBACK_SOURCES`.

## 4. Proxy
`KCEX_PROXY=http://host:port` or `socks5://user:pass@host:port` (SOCKS needs `pip install PySocks`). Used for KCEX REST,
KCEX WS and (by default) Telegram. `FALLBACK_PROXY` for fallback venues, `TELEGRAM_PROXY` to override Telegram.

## 5. Live smoke results (sandbox, 2026-12-03)
`python -m kcex_agent --check`: KCEX REST direct OK (BTC_USDT ~59.3k, 829 USDT perpetuals), klines OK; MEXC/Gate/OKX OK;
Binance 451, Bybit 403 (detected as region blocks); TradingView KCEX quote OK; KCEX WS 403 -> MEXC edge WS fallback
connected. `KCEX_LIVE=1 pytest tests/test_live_smoke.py` passed.
