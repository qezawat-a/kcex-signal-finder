import urllib.request
from kcex_agent.symbols import parse_intervals
from kcex_agent.net import _build_opener


def test_parse_intervals_list_skips_unsupported():
    assert parse_intervals("1m,7m,5m,15m") == ["1m", "5m", "15m"]
    assert parse_intervals("") == ["15m"]
    assert parse_intervals("1h, 4h") == ["1h", "4h"]
    assert parse_intervals("7m", "1h") == ["1h"]


def test_direct_proxy_ignores_env(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    op = _build_opener("direct")
    ph = [h for h in op.handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert all(not h.proxies for h in ph)
