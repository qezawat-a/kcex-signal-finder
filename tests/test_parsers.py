import json

import pytest

from kcex_agent.data import kcex as kx
from kcex_agent.data.fallbacks import TradingViewKcex
from kcex_agent.data.ws import decode_frame, sub_message, deal_to_trade_from_ws
from kcex_agent.net import RateLimited, RegionBlocked, SourceError, detect_block
from kcex_agent.symbols import norm_interval, norm_symbol, to_venue
from conftest import FIX, load


def test_ticker_fixture():
    sizes = {c.symbol: c.contract_size for c in kx.parse_contracts_v2(load("kcex_detailv2.json"))}
    ts = kx.parse_tickers(load("kcex_ticker_all.json"), "kcex", sizes)
    assert all(t.symbol.endswith("_USDT") for t in ts)
    btc = next(t for t in ts if t.symbol == "BTC_USDT")
    assert btc.last > 0 and btc.volume_usdt > 1e8
    assert btc.change_pct == pytest.approx(-0.65, abs=1.0)
    assert btc.funding_rate is not None and abs(btc.funding_rate) < 0.01
    # holdVol (contracts) * contractSize (0.0001) * price
    assert btc.open_interest_usdt == pytest.approx(btc.open_interest * 0.0001 * btc.last)
    usdc = kx.parse_tickers(load("kcex_ticker_all.json"), "kcex", quote="USDC")
    assert usdc and all(t.symbol.endswith("_USDC") for t in usdc)


def test_kline_fixture():
    ks = kx.parse_klines(load("kcex_kline_btc_min15.json"))
    assert len(ks) == 2000
    assert all(b.t - a.t == 900 for a, b in zip(ks, ks[1:]))
    assert all(k.l <= min(k.o, k.c) and k.h >= max(k.o, k.c) for k in ks)


def test_depth_deals_funding_fixtures():
    d = kx.parse_depth(load("kcex_depth.json"), "BTC_USDT")
    assert d.bids[0][0] < d.asks[0][0]
    assert -1 <= d.imbalance(5) <= 1 and d.spread_pct() >= 0
    trs = kx.parse_deals(load("kcex_deals.json"), "BTC_USDT", 0.0001)
    assert trs[0].side == "SELL" and trs[1].side == "BUY"
    assert trs[0].notional_usdt == pytest.approx(59272.6 * 19500 * 0.0001)
    f = kx.parse_funding(load("kcex_funding_rate.json"))
    assert f.rate == 0.000059 and f.cycle_hours == 8 and f.next_settle_ms > 0


def test_contract_parsers():
    cs = kx.parse_contracts_v2(load("kcex_detailv2.json"))
    btc = next(c for c in cs if c.symbol == "BTC_USDT")
    assert btc.contract_size == 0.0001 and btc.max_leverage == 125 and btc.base == "BTC"
    assert any(c.is_new for c in cs)


def test_api_error_and_rate_limit():
    with pytest.raises(RateLimited):
        kx.parse_tickers({"success": False, "code": 510, "message": "Request frequency limit exceeded"})
    with pytest.raises(SourceError):
        kx.parse_klines({"success": False, "code": 1001, "message": "contract not exist"})


def test_region_block_detection():
    html = (FIX.parent / "fixtures").joinpath("kcex_ticker_all.json")  # any file exists
    page = b"<html>The system is temporarily unavailable for maintenance ... static.kcex.com/front/maintenance/logo.png</html>"
    assert detect_block(403, page, "text/html")
    assert detect_block(451, b'{"msg":"Service unavailable from a restricted location"}', "application/json")
    assert detect_block(200, b'{"ok":1}', "application/json") is None
    assert issubclass(RegionBlocked, SourceError)


def test_tradingview_parse():
    ts = TradingViewKcex.parse(load("tv_scan.json"))
    assert {t.symbol for t in ts} == {"BTC_USDT", "ETH_USDT"}
    assert all(t.source == "tradingview-kcex" for t in ts)


def test_ws_helpers():
    m = sub_message("deal", "btc")
    assert m == {"method": "sub.deal", "param": {"symbol": "BTC_USDT", "compress": True}}
    assert sub_message("kline", "eth", "4h")["param"]["interval"] == "Hour4"
    import gzip
    raw = json.dumps(load("kcex_ws_deal.json")).encode()
    assert decode_frame(gzip.compress(raw))["channel"] == "push.deal"
    assert decode_frame(raw.decode())["symbol"] == "TRX_USDT"
    t = deal_to_trade_from_ws(load("kcex_ws_deal.json")["data"][0], "TRX_USDT", 100)
    assert t.side == "BUY" and t.notional_usdt == pytest.approx(0.33793 * 2 * 100)


@pytest.mark.parametrize("raw,exp", [("btc", "BTC_USDT"), ("BTCUSDT", "BTC_USDT"), ("eth-usdt-swap", "ETH_USDT"),
                                     ("KCEX:SOLUSDT.P", "SOL_USDT"), ("btc/usdt", "BTC_USDT"), ("1000PEPE_USDT", "1000PEPE_USDT"),
                                     ("ethusdc", "ETH_USDC")])
def test_symbols(raw, exp):
    assert norm_symbol(raw) == exp


def test_venue_and_intervals():
    assert to_venue("btc", "okx") == "BTC-USDT-SWAP"
    assert to_venue("btc", "binance") == "BTCUSDT"
    assert to_venue("btc", "tv") == "KCEX:BTCUSDT.P"
    assert norm_interval("Min15") == "15m" and norm_interval("1H") == "1h" and norm_interval("Hour4") == "4h"
    assert norm_interval("1M") == "1M"
    with pytest.raises(ValueError):
        norm_interval("7x")


def test_fallback_fixtures_okx_gate():
    okx = load("okx_candles.json")
    assert okx["code"] == "0" and len(okx["data"][0]) >= 6
    gate = load("gate_candles.json")
    assert {"o", "h", "l", "c", "v", "t"} <= set(gate[0])
