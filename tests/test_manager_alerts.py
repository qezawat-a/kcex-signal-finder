import asyncio
import time

import pytest

from kcex_agent.alerts import AlertEngine, parse_alert_text
from kcex_agent.data.manager import DataManager
from kcex_agent.storage import Store
from conftest import FakeSource, run


def test_fallback_on_region_block(settings):
    dm = DataManager(settings, sources=[FakeSource("kcex", fail="blocked"), FakeSource("mexc")])
    ts = run(dm.tickers())
    assert ts and ts[0].source == "mexc"
    assert dm.region_blocked
    st = run(dm.status())
    assert st.region_blocked and "KCEX_PROXY" in st.message and st.active_source == "mexc"
    ks, src = run(dm.klines("ETH_USDT", "1h", limit=100))
    assert src == "mexc" and len(ks) == 100


def test_primary_used_when_ok(settings):
    dm = DataManager(settings, sources=[FakeSource("kcex"), FakeSource("mexc")])
    ks, src = run(dm.klines("BTC_USDT", "15m", limit=50))
    assert src == "kcex"
    assert not dm.region_blocked


def test_all_sources_down(settings):
    from kcex_agent.net import SourceError
    dm = DataManager(settings, sources=[FakeSource("kcex", fail="down"), FakeSource("mexc", fail="down")])
    with pytest.raises(SourceError):
        run(dm.klines("BTC_USDT"))


@pytest.mark.parametrize("text,kind", [("BTC > 65000", "price"), ("eth < 1500", "price"), ("sol cross 150", "price"),
                                       ("btc move 2% 5m", "move"), ("btc 15m rsi(14) < 30", "indicator"),
                                       ("funding 0.1%", "funding"), ("whale 500k", "whale"), ("listing", "listing"),
                                       ("scan breakouts", "scanner"), ("sol strategy ema_cross 1h", "strategy"),
                                       ("btc oi 5% 60m", "oi")])
def test_parse_alert_text(text, kind):
    k, sym, params = parse_alert_text(text)
    assert k == kind


def test_parse_alert_values():
    assert parse_alert_text("BTC > 65,000") == ("price", "BTC_USDT", {"op": ">=", "value": 65000.0})
    assert parse_alert_text("whale 1.5m btc")[2]["min_usdt"] == 1.5e6
    with pytest.raises(ValueError):
        parse_alert_text("make me rich")


def test_price_alert_fires_once_and_dedup(app):
    btc = run(app.data.ticker("BTC_USDT"))
    aid = app.store.alert_add("price", "BTC_USDT", {"op": ">=", "value": btc.last - 1}, once=True)
    fires = run(app.alerts.check_all())
    assert len(fires) == 1 and fires[0].alert_id == aid
    for f in fires:
        run(app.notifier.fire(f))
    assert run(app.alerts.check_all()) == []  # once -> deactivated
    assert app.store.alerts() == []


def test_repeating_alert_cooldown(app):
    app.store.alert_add("funding", "*", {"abs_min": 0.0}, once=False, cooldown=3600)
    first = run(app.alerts.check_all())
    assert first
    for f in first:
        run(app.notifier.fire(f))
    second = run(app.alerts.check_all())
    assert second == [], "cooldown/dedup must suppress identical alerts"
    assert app.alerts.allow("never-seen", 3600)


def test_indicator_and_strategy_alerts(app):
    app.store.alert_add("indicator", "ETH_USDT", {"condition": "close > 0", "timeframe": "1h"}, once=False, cooldown=0)
    fires = run(app.alerts.check_all())
    assert any(f.kind == "indicator" for f in fires)


def test_whale_alert_from_ws_trades(app):
    from kcex_agent.data.models import Trade
    app.store.alert_add("whale", "*", {"min_usdt": 100000}, once=False, cooldown=0)
    app.alerts.on_trades([Trade("BTC_USDT", 60000, 50000, "BUY", int(time.time() * 1000), 300000.0)])
    fires = run(app.alerts.check_all())
    assert any(f.kind == "whale" and "BTC_USDT" in f.title for f in fires)


def test_fallback_label_in_alert(settings, tmp_path):
    from kcex_agent.engine import App
    dm = DataManager(settings, sources=[FakeSource("kcex", fail="blocked"), FakeSource("mexc")])
    a = App(settings, Store(str(tmp_path / "x.db")), dm)
    a.store.alert_add("price", "BTC_USDT", {"op": ">=", "value": 1})
    f = run(a.alerts.check_all())[0]
    assert "FALLBACK:mexc" in f.body
