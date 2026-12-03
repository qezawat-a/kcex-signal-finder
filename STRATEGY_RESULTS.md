# Strategy research on KCEX USDT perpetuals (2026-12-03)

**Bottom line:** almost nothing works on KCEX perps once fees are included. **No 15m setup survived.** The 10 built-in
strategies at their default settings lose money on every timeframe; the one exception is 1h `bb_breakout`, which is
roughly break-even. Three configurations held up out-of-sample and on symbols the search never saw. They are now
presets: `best_bb_squeeze_st_1h`, `best_supertrend_adx_4h` and `best_supertrend_daily_4h`. Their edges are
**small** (out-of-sample PF 1.27–1.52, +0.10 to +0.26 R per trade) and the 4h presets have **few trades** (66–90
pooled across 10 symbols in about 11 months). Treat them as better-than-default filters, not as proven money makers.
This is research, not financial advice. Nothing here trades.

## Method
* **Data:** KCEX public REST klines (`www.kcex.com/fapi/v1/contract/kline`), last price, paginated.
  * 15m: 1 year (2025-12-03 → 2026-12-03, 35k bars per symbol)
  * 1h: 2 years (2024-12-03 → 2026-12-03, 17.5k bars)
  * 4h: 3 years (2023-12-04 → 2026-12-03, 6.6k bars; HYPE from 2024-12-18)
  * KCEX serves more history than this; these were the windows chosen.
* **Research universe:** BTC, ETH, SOL, XRP, BNB, DOGE, ZEC, HYPE, SUI, LINK (`_USDT`).
* **Unseen-symbol check:** ADA, AVAX, LTC, DOT, TRX, BCH, NEAR, APT. These were not used to choose anything.
* **Grid:** about 17,000 configs per timeframe (50,688 configs in total, each run on 10 symbols), built from:
  * 30 entry signals: the 10 built-ins plus variants such as EMA 9/21, 20/50 and 50/200 crosses, RSI 30/70, 25/75
    and momentum levels, MACD signal and zero crosses, Bollinger breakout and reversion, Supertrend (10,3), (10,2)
    and (14,4), Donchian 20 and 55, VWAP, Ichimoku, Stoch RSI, RSI divergence, and EMA20 pullback.
  * 12 filters: none, EMA200 trend, ADX>20 or >25, volume > 1.5× SMA20, higher-timeframe (next TF up) close vs
    EMA50, higher-timeframe Supertrend direction, and combinations of these.
  * 48 exit sets: SL 1, 1.5 or 2 ATR; TP 1/2, 1.5/3, 2/4 or 3/6 ATR; full exit at TP1 or 50% partial with a
    break-even stop; time stop at 48 or 96 bars.
* **Trade model:** the repo's `run_backtest`. The signal fires on a bar close and the trade enters at the next bar's
  open. If SL and TP fall inside the same bar, SL counts first. One position per symbol at a time.
  **Fees are 0.03% per side**: the KCEX taker fee of 0.01% plus a 0.02% slippage allowance. Funding is not modelled.
  A fast simulator was checked to give trade-for-trade the same results as `run_backtest`.
* **Overfitting controls:**
  * Settings were chosen on the first 70% of each symbol's history (in-sample, IS) and reported on the last 30%
    (out-of-sample, OOS). The OOS window was also split into two halves to check stability.
  * A config needed at least 150 pooled IS trades, IS PF > 1.1 and a positive IS result on at least 6 of 10 symbols.
  * Families (entry + filter) were judged on how many of their 48 exit variants were positive both IS and OOS,
    so a single lucky parameter set could not carry them.
  * Finalists then had to stay profitable on the 8 unseen symbols and with fees doubled (0.06% per side).
* **Metrics are pooled over all symbols** at 1 R risk per trade. Max DD is the deepest peak-to-trough drop in R on
  the pooled, time-ordered equity curve, with all symbols trading at once.
* **Caveat on selection:** the OOS window was used when ranking families, so it is not perfectly clean. The
  unseen-symbol test is the cleanest evidence.

## Top configurations (added as presets)
Out-of-sample, research universe (10 symbols):

| Preset | Strategy | TF | Symbols | OOS PF | Win rate | Exp. (R) | Max DD (R) | Trades | Symbols + | t-stat |
|---|---|---|---|---|---|---|---|---|---|---|
| `best_supertrend_adx_4h` | Supertrend(14,4) flip + close>EMA200 (<) + ADX(14)>20; SL 2 ATR, TP 3 ATR full | 4h | 10 majors | **1.52** | 52.2% | +0.255 | 9.2 | 90 | 8/10 | 1.97 |
| `best_supertrend_daily_4h` | Supertrend(10,3) flip + volume>1.5×SMA20, with the **daily** close vs EMA50; SL 1.5 ATR, TP 1 ATR full | 4h (+1d filter) | 10 majors | **1.33** | 69.7% | +0.103 | 6.3 | 66 | 6/10 | 1.11 |
| `best_bb_squeeze_st_1h` | built-in `bb_breakout` (squeeze + volume), with the **4h** Supertrend(10,3) direction; SL 2 ATR, 50% at 3 ATR, then BE, rest at 6 ATR | 1h (+4h filter) | 10 majors | **1.27** | 51.8% | +0.137 | 13.9 | 394 | 8/10 | 2.20 |

Robustness of the same three presets:

| Preset | IS PF / Exp / n | OOS 1st half Exp | OOS 2nd half Exp | OOS PF with 2× fees | Unseen 8 symbols, OOS PF / Exp / n | Unseen symbols + |
|---|---|---|---|---|---|---|
| `best_supertrend_adx_4h` | 1.74 / +0.337 / 213 | +0.263 | +0.239 | 1.48 | 1.06 / +0.033 / 74 | 4/8 |
| `best_supertrend_daily_4h` | 1.66 / +0.178 / 152 | −0.070 | +0.178 | 1.26 | **1.80 / +0.204 / 44** | 7/8 |
| `best_bb_squeeze_st_1h` | 1.21 / +0.115 / 850 | +0.023 | +0.239 | 1.19 | **1.21 / +0.112 / 350** | 7/8 |

Periods:
* 4h: IS 2023-12-04 → 2026-01-08, OOS 2026-01-08 → 2026-12-03.
* 1h: IS 2024-12-03 → 2026-04-28, OOS 2026-04-28 → 2026-12-03.

OOS expectancy by symbol (trades, R):
* `best_bb_squeeze_st_1h`:
  * Research universe: BTC 37/+0.21, ETH 35/+0.38, SOL 37/+0.14, XRP 41/−0.15, BNB 46/+0.28, DOGE 43/+0.02,
    ZEC 31/−0.05, HYPE 40/+0.29, SUI 36/+0.07, LINK 48/+0.15.
  * Unseen symbols: ADA +0.02, AVAX +0.14, LTC +0.21, DOT +0.16, TRX +0.16, BCH +0.23, NEAR −0.21, APT +0.19.
* `best_supertrend_adx_4h`: BTC 12/+0.20, ETH 7/+0.02, SOL 8/+0.24, XRP 11/+0.52, BNB 7/−0.03, DOGE 11/−0.11,
  ZEC 14/+0.53, HYPE 5/+0.93, SUI 8/+0.24, LINK 7/+0.01.
* `best_supertrend_daily_4h`: BTC 6/−0.20, ETH 8/−0.44, SOL 5/−0.02, XRP 11/+0.19, BNB 5/+0.21, DOGE 8/−0.01,
  ZEC 9/+0.22, HYPE 3/+0.65, SUI 4/+0.51, LINK 7/+0.38.

**Honest read:**
* **`best_bb_squeeze_st_1h` is the most credible preset.** It has the most trades (394 OOS), both OOS halves are
  positive, it survives doubled fees, and it works on unseen symbols.
* **`best_supertrend_adx_4h` has the best OOS numbers but is the most fragile.** It is barely positive on unseen
  symbols (PF 1.06) and has about 9 trades per symbol per year.
* **`best_supertrend_daily_4h` is a high-win-rate, small-win setup.** It is weak on BTC and ETH and lost money in the
  first OOS half.
* **None of the three is statistically strong.** Their t-stats are 1.1 to 2.2, after testing tens of thousands of
  configs.

## Rejected near-misses
These failed the unseen-symbol test, so they were not added:

| Config | TF | In-universe OOS PF / Exp / n | Unseen-symbol OOS PF / Exp / n |
|---|---|---|---|
| `bb_breakout` + 4h close>EMA50, SL 1 ATR, 3/6 partial | 1h | 1.29 / +0.178 / 496 | 0.92 / −0.055 / 418 |
| EMA20/50 cross + volume>1.5×, SL 2 ATR, 3/6 partial | 4h | 1.52 / +0.246 / 69 | 0.54 / −0.357 / 64 |
| VWAP cross + RSI + ADX>20 + 4h Supertrend, SL 1 ATR, 2/4 partial | 1h | 1.10 / +0.053 / 1228 | 0.98 / −0.009 / 974 |

## Built-in strategies at default settings
Settings: SL 1.5 ATR, TP 1.5 ATR full exit, 48-bar time stop, fees 0.03% per side. OOS, 10 symbols.

| Strategy | 15m PF / Exp | 1h PF / Exp | 4h PF / Exp |
|---|---|---|---|
| ema_cross | 0.81 / −0.093 | 0.91 / −0.039 | 0.92 / −0.039 |
| rsi_reversal | 0.80 / −0.101 | 0.85 / −0.074 | 1.03 / +0.014 |
| macd_trend | 0.89 / −0.048 | 0.83 / −0.082 | 0.98 / −0.008 |
| bb_breakout | 0.80 / −0.101 | 1.06 / +0.026 | 0.73 / −0.135 |
| supertrend_flip | 0.78 / −0.115 | 0.89 / −0.053 | 0.82 / −0.091 |
| donchian_breakout | 0.83 / −0.087 | 0.96 / −0.017 | 0.87 / −0.065 |
| vwap_reclaim | 0.85 / −0.072 | 0.98 / −0.009 | – |
| ichimoku_breakout | 0.83 / −0.086 | 0.85 / −0.076 | 0.93 / −0.031 |
| stochrsi_bounce | 0.86 / −0.071 | 1.00 / −0.002 | 1.19 / +0.084 (IS 0.89) |
| rsi_divergence | 0.78 / −0.116 | 0.69 / −0.178 | 0.73 / −0.154 |

Grid-wide findings:
* **15m:** only 0.5% of the 17,280 configs were positive in-sample, and none passed the gates. With ATR-sized stops,
  fees and slippage eat the edge on 15m.
* **4h:** 63% of configs were positive in-sample (2024–2025, a trending period) but only 40% out-of-sample (2026).
  That gap shows how strongly the regime changed, and it is why single-symbol or single-period winners are not
  trustworthy.

## Using the presets
```
/scan best_signals                         # all three presets over top-volume KCEX perps (hit = trigger on last closed bar)
/scan best_bb_squeeze_st_1h                # one preset
/scanx {"strategy": "best_supertrend_adx_4h", "symbols": ["BTC","ETH","SOL","XRP","BNB","DOGE"]}
/signal ETH best_bb_squeeze_st_1h          # uses the preset's own timeframe + HTF filter
/bt SOL best_supertrend_daily_4h 4h 365    # backtest uses the preset's exit mode
/alert scan best_signals                   # alarm whenever any preset triggers anywhere
/alert btc strategy best_supertrend_adx_4h # per-symbol alarm; timeframe defaults to the preset's (4h)
```
Notes:
* The presets were researched on crypto majors only. KCEX also lists stock, ETF and commodity perps (SKHYNIX, XAU,
  and others). These are untested, so restrict the scan with `symbols` or a watchlist if you want to stay inside the
  tested universe.
* User strategies can now use the same higher-timeframe filter: `htf`, `htf_long` and `htf_short`, plus `mode`.

## Reproduce
`research/` holds the harness:
* `fetch.py` caches the klines.
* `harness.py <tf> <SYM>` runs the grid for one symbol.
* `aggregate.py` and `family.py` handle the IS/OOS selection.
* `finalists.py` and `holdout_syms.py` run the finalist and unseen-symbol checks.

Pure Python, no numpy. The full grid takes about 15 CPU-minutes.
