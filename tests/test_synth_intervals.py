from kcex_agent.data.manager import aggregate_klines
from kcex_agent.data.models import Kline
from kcex_agent.symbols import parse_intervals


def test_aggregate_3m():
    rows = [Kline(t=180 * 10 + i * 60, o=i, h=i + 1, l=i - 1, c=i + 0.5, v=1, q=2) for i in range(6)]
    out = aggregate_klines(rows, 180)
    assert len(out) == 2 and out[0].o == 0 and out[0].c == 2.5 and out[0].h == 3 and out[0].v == 3


def test_intervals_accept_2m_3m():
    assert parse_intervals("1m,2m,3m,5m") == ["1m", "2m", "3m", "5m"]
