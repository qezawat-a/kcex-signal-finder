import pytest

from kcex_agent.dsl import DSLError, Rule, normalize_condition, validate
from kcex_agent.indicators import Series
from kcex_agent.strategies import BUILTIN, Strategy, get_strategy, suggest_levels
from conftest import synthetic_klines


@pytest.fixture
def series():
    return Series(synthetic_klines(500))


def test_parse_and_eval(series):
    r = Rule("rsi(14) < 101 and close > 0")
    assert r.last(series) is True
    assert Rule("not (close < 0)").last(series) is True
    assert Rule("close * 2 > close + 0.0001").last(series) is True
    assert Rule("(high - low) >= 0").last(series)


def test_unknown_names_rejected():
    with pytest.raises(DSLError):
        Rule("foo(14) > 3")
    with pytest.raises(DSLError):
        Rule("closee > 3")
    assert validate("__import__('os')") is not None
    assert validate("rsi(14) <") is not None


def test_shift_and_cross(series):
    i = len(series) - 1
    ema9, ema21 = series.get("ema", 9), series.get("ema", 21)
    r = Rule("crosses_above(ema(9), ema(21))")
    hits = [j for j in range(30, len(series)) if r.at(series, j)]
    assert hits, "expected at least one cross on oscillating data"
    j = hits[0]
    assert ema9[j - 1] <= ema21[j - 1] and ema9[j] > ema21[j]
    assert Rule("shift(close, 1)").at(series, i) == series.c[i - 1]


def test_highest_lowest_change(series):
    i = len(series) - 1
    assert Rule("highest(close, 5)").at(series, i) == max(series.c[i - 4:i + 1])
    ch = Rule("change(4)").at(series, i)
    assert ch == pytest.approx((series.c[i] / series.c[i - 4] - 1) * 100)


def test_normalize_json_conditions():
    expr = normalize_condition({"all": ["rsi(14) < 30", {"any": ["close > ema(200)", "adx(14) > 25"]}]})
    Rule(expr)
    assert "and" in expr and "or" in expr
    assert normalize_condition({"left": "rsi(14)", "op": "<", "right": 30}) == "rsi(14) < 30"


def test_all_builtins_compile_and_run(series):
    for name, d in BUILTIN.items():
        st = Strategy.from_dict(d, name)
        assert st.warmup() > 1
        for i in range(st.warmup(), len(series)):
            st.signal_at(series, i)


def test_get_strategy_variants(tmp_path):
    from kcex_agent.storage import Store
    store = Store(str(tmp_path / "s.db"))
    store.strategy_save("mine", {"long": "rsi(14) < 30", "timeframe": "1h"})
    assert get_strategy("mine", store).timeframe == "1h"
    assert get_strategy("ema_cross").name == "ema_cross"
    assert get_strategy("rsi(14) < 30").name == "adhoc"
    with pytest.raises(DSLError):
        get_strategy("nope")


def test_levels_long_short(series):
    i = len(series) - 1
    lv = suggest_levels(series, i, "LONG")
    assert lv["sl"] < lv["entry"] < lv["tp1"] < lv["tp2"] and lv["rr"] > 0
    sv = suggest_levels(series, i, "SHORT")
    assert sv["sl"] > sv["entry"] > sv["tp1"] > sv["tp2"]
