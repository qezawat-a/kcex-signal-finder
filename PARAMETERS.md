# KCEX futures public API - parameter & field map

All discovered from live responses on 2026-12-03 (fixtures in `tests/fixtures/`). Symbols are `BASE_QUOTE`
(`BTC_USDT`, `1000PEPE_USDT`; USDC-margined: `BTC_USDC` - ignored, futures USDT-M only). Times: kline `time` in
**seconds**, everything else **milliseconds**. Envelope: `{"success":true,"code":0,"data":...}`; errors
`{"success":false,"code":<n>,"message":"..."}` (510 = rate limit).

## Symbol conversions (`kcex_agent/symbols.py`)
| Input | Canonical |
|---|---|
| `btc`, `BTCUSDT`, `btc/usdt`, `BTC-USDT-SWAP`, `KCEX:BTCUSDT.P` | `BTC_USDT` |
| to OKX / Binance+Bybit / TradingView | `BTC-USDT-SWAP` / `BTCUSDT` / `KCEX:BTCUSDT.P` |

## Intervals
| Canonical | KCEX/MEXC | OKX | Gate | Binance | Bybit |
|---|---|---|---|---|---|
| 1m | Min1 | 1m | 1m | 1m | 1 |
| 5m | Min5 | 5m | 5m | 5m | 5 |
| 15m | Min15 | 15m | 15m | 15m | 15 |
| 30m | Min30 | 30m | 30m | 30m | 30 |
| 1h | Min60 | 1H | 1h | 1h | 60 |
| 4h | Hour4 | 4H | 4h | 4h | 240 |
| 8h | Hour8 | 8H | 8h | 8h | 480 |
| 1d | Day1 | 1D | 1d | 1d | D |
| 1w | Week1 | 1W | 7d | 1w | W |
| 1M | Month1 | 1M | 30d | 1M | M |

## `GET /ticker[?symbol=]`
| Field | Meaning | Mapped to `Ticker.` |
|---|---|---|
| contractId | internal id | - |
| symbol | `BTC_USDT` | symbol |
| lastPrice | last trade | last |
| bid1 / ask1 | best bid / ask | bid / ask |
| volume24 | 24h volume in **contracts** | volume_contracts |
| amount24 | 24h turnover in **USDT** | volume_usdt |
| holdVol | open interest in **contracts** | open_interest (x contractSize x last = open_interest_usdt) |
| high24Price / lower24Price | 24h high / low | high24 / low24 |
| riseFallRate | change since the **UTC+8 day open** (00:00 Beijing), fraction - NOT 24h | fallback only (WS frames) |
| riseFallValue | 24h change, price units | - |
| riseFallRates | `{zone:"UTC+8", r, v, r7, r30, r90, r180, r365}` multi-period change | - |
| riseFallRatesOfTimezone | `[rolling 24h, UTC+0 day, UTC+8 day]`; element 0 = the 24h % the KCEX app shows | change_pct (x100), open24 |
| highPrices / lowPrices | highs/lows over [1d,7d?..] windows (7 values) | - |
| indexPrice | index | index_price |
| fairPrice | mark price | mark_price |
| fundingRate | current period rate (fraction) | funding_rate |
| maxBidPrice / minAskPrice | price band limits | - |
| timestamp | ms | ts |

## `GET /kline/{symbol}?interval=&start=&end=` (also `/kline/index_price/`, `/kline/fair_price/`)
Columnar: `time[] (s)`, `open[] high[] low[] close[]`, `vol[]` (contracts), `amount[]` (USDT),
`realOpen[] realHigh[] realLow[] realClose[]`. ≤ ~2000 rows per request; `start`/`end` in seconds.

## `GET /depth/{symbol}?limit=`
`asks[] / bids[]`: `[price, volume(contracts), orderCount]`, `version`, `timestamp`.

## `GET /deals/{symbol}?limit=` and WS `push.deal`
`p` price, `v` volume (contracts), `T` taker side (1 = buy, 2 = sell), `O` open/close flag, `M` maker flag
(self-trade marker in MEXC docs), `t` ms. Notional USDT = `p x v x contractSize`.

## `GET /funding_rate/{symbol}`
`symbol, fundingRate, maxFundingRate, minFundingRate, collectCycle (h), nextSettleTime (ms), timestamp`.
History: `/funding_rate/history?symbol=&page_num=&page_size=` -> `{pageSize,totalCount,totalPage,currentPage,
resultList:[{symbol,fundingRate,settleTime,collectCycle}]}`.

## `GET /index_price/{symbol}` / `GET /fair_price/{symbol}`
`{symbol, indexPrice|fairPrice, timestamp}`.

## `GET /detail?symbol=` (long keys) vs `GET /detailV2?client=web` (short keys)
| detail | detailV2 | meaning |
|---|---|---|
| symbol | symbol | |
| displayName / displayNameEn | dn / dne | display names |
| baseCoin / quoteCoin / settleCoin | bc / qc / sc | coins |
| baseCoinName / quoteCoinName | bcn / qcn | |
| futureType | ft | 1 = perpetual |
| contractSize | cs | coins per contract |
| minLeverage / maxLeverage | minL / maxL | |
| priceScale / volScale / amountScale | ps / vs / as | decimals |
| priceUnit / volUnit | pu / vu | tick size / lot |
| minVol / maxVol | minV / maxV | order size limits (contracts) |
| bidLimitPriceRate / askLimitPriceRate | blpr / alpr | price band |
| takerFeeRate / makerFeeRate | tfr / mfr | fees |
| maintenanceMarginRate / initialMarginRate | mmr / imr | |
| riskBaseVol / riskIncrVol / riskIncrMmr / riskIncrImr / riskLevelLimit / riskLongShortSwitch / riskLevelType | rbv / riv / rim / rii / rll / rlss / rlty | risk tiers |
| riskLevelMapping | - | JSON string of tiers |
| indexOrigin | io | index source exchanges |
| state | state | 0 = trading, 3 = delisted/paused |
| isNew / isHot / isHidden | in / ih / ihd | flags (new listing detection uses `in` + creation time) |
| conceptPlate | cp | sector tags |
| riskLimitType | rlt | BY_VOLUME |
| maxNumOrders | mno | |
| marketOrderPriceLimitRate1/2 | moplr1 | |
| triggerProtect | tp | |
| appraisal / automaticDelivery | ae / - | |
| depthStepList | dsl | order-book grouping steps |
| limitMaxVol | lmv | |
| threshold | tsd | |
| baseCoinIconUrl | bciu | coin icon |
| createTime | ct | listing time (ms) |
| apiAllowed | - | |
| - | tdhld / tdlsr / tdliq / hmliq / ln / skw | UI flags / search keywords (not used) |

## Internal scanner parameters (`/api/scan`, `scan` tool)
`preset`, `timeframe`, `min_volume`, `min_change`, `max_change`, `min_abs_change`, `funding_abs_min`, `min_funding`,
`max_funding`, `oi_change_min` (+`oi_window` s), `range_pos_min`, `range_pos_max` (0..1 in 24h range), `new_only`,
`kline_checks`, `top_n`, `limit`, `condition` (DSL), `require_any` / `require_all` (condition names), `min_atr_pct`,
`min_vol_spike`, `rsi_below`, `rsi_above`, `min_score`, `include_depth` (+`min_imbalance`), `symbols` (list or
watchlist name), `sort_by` (`score volume change -change abs_change abs_funding funding oi_change atr_pct vol_spike`), `top`,
`strategy` (a strategy name, list or DSL expression: a hit is that strategy triggering on the last closed bar, with
entry/SL/TP levels in `metrics.strategy_signals`; `timeframe` then overrides the strategy's own).

Presets: top_movers, gainers, losers, volume_leaders, funding_extremes, oi_surge, near_24h_high, near_24h_low,
new_listings, volume_spike, breakouts, oversold, overbought, trend_flips, divergences, liquidation_moves, volatile,
best_setups, plus strategy presets best_signals (all three researched presets), best_bb_squeeze_st_1h,
best_supertrend_adx_4h and best_supertrend_daily_4h (see STRATEGY_RESULTS.md).

## Strategy fields (built-in, saved, or JSON)
`long`, `short` (DSL), `timeframe`, `sl_atr`, `tp_atr` [tp1, tp2], `max_bars`, `description`, and optionally:
* `htf` (e.g. `4h`), `htf_long` and `htf_short`: DSL evaluated on the higher timeframe, resampled from the strategy's
  own bars. Only fully closed HTF bars are used, so there is no look-ahead.
* `mode`: `tp1` or `partial`. This is the preferred backtest exit mode.
