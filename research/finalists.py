import json, sys, time, math
from harness import load_series, SYMBOLS, HERE
from types import SimpleNamespace
from kcex_agent.backtest import run_backtest
from kcex_agent.strategies import Strategy, BUILTIN
BB = BUILTIN["bb_breakout"]
CANDS = {
 "best_bb_squeeze_1h": dict(timeframe="1h", long=BB["long"], short=BB["short"], htf="4h", htf_long="close > ema(50)", htf_short="close < ema(50)", sl_atr=1.0, tp_atr=[3.0, 6.0], max_bars=96, mode="partial"),
 "best_bb_squeeze_st_1h": dict(timeframe="1h", long=BB["long"], short=BB["short"], htf="4h", htf_long="supertrend_dir(10, 3) == 1", htf_short="supertrend_dir(10, 3) == -1", sl_atr=2.0, tp_atr=[3.0, 6.0], max_bars=96, mode="partial"),
 "best_vwap_trend_1h": dict(timeframe="1h", long="crosses_above(close, vwap()) and rsi(14) > 50 and adx(14) > 20", short="crosses_below(close, vwap()) and rsi(14) < 50 and adx(14) > 20", htf="4h", htf_long="supertrend_dir(10, 3) == 1", htf_short="supertrend_dir(10, 3) == -1", sl_atr=1.0, tp_atr=[2.0, 4.0], max_bars=96, mode="partial"),
 "best_supertrend_adx_4h": dict(timeframe="4h", long="supertrend_dir(14, 4) == 1 and shift(supertrend_dir(14, 4), 1) == -1 and close > ema(200) and adx(14) > 20", short="supertrend_dir(14, 4) == -1 and shift(supertrend_dir(14, 4), 1) == 1 and close < ema(200) and adx(14) > 20", sl_atr=2.0, tp_atr=[3.0, 6.0], max_bars=96, mode="tp1"),
 "best_ema_volume_4h": dict(timeframe="4h", long="crosses_above(ema(20), ema(50)) and volume > 1.5 * vol_sma(20)", short="crosses_below(ema(20), ema(50)) and volume > 1.5 * vol_sma(20)", sl_atr=2.0, tp_atr=[3.0, 6.0], max_bars=96, mode="partial"),
 "best_supertrend_daily_4h": dict(timeframe="4h", long="supertrend_dir(10, 3) == 1 and shift(supertrend_dir(10, 3), 1) == -1 and volume > 1.5 * vol_sma(20)", short="supertrend_dir(10, 3) == -1 and shift(supertrend_dir(10, 3), 1) == 1 and volume > 1.5 * vol_sma(20)", htf="1d", htf_long="close > ema(50)", htf_short="close < ema(50)", sl_atr=1.5, tp_atr=[1.0, 2.0], max_bars=48, mode="tp1"),
}
def stats(tr):
    n = len(tr)
    if not n: return dict(n=0)
    rs = [t["r"] for t in tr]
    gp = sum(r for r in rs if r > 0); gl = -sum(r for r in rs if r <= 0)
    eq = pk = dd = 0
    for t in sorted(tr, key=lambda t: t["exit_t"]):
        eq += t["r"]; pk = max(pk, eq); dd = max(dd, pk - eq)
    return dict(n=n, pf=round(gp / gl, 2) if gl else 99, wr=round(sum(r > 0 for r in rs) / n * 100, 1), exp=round(sum(rs) / n, 3), tot=round(sum(rs), 1), dd=round(dd, 1),
                L=sum(t["side"] == "LONG" for t in tr), S=sum(t["side"] == "SHORT" for t in tr),
                expL=round(sum(t["r"] for t in tr if t["side"]=="LONG")/max(1,sum(t["side"]=="LONG" for t in tr)),3),
                expS=round(sum(t["r"] for t in tr if t["side"]=="SHORT")/max(1,sum(t["side"]=="SHORT" for t in tr)),3))
def evaluate(name, d, fee=0.03):
    st = Strategy.from_dict(d, name)
    IS, OOS, per = [], [], {}
    span = {}
    for sym in SYMBOLS:
        s = load_series(sym, st.timeframe)
        ks = s.k
        split_t = s.t[int(len(s) * 0.7)]
        r = run_backtest(ks, st, sym, st.timeframe, mode=st.mode, fee_pct=fee, keep_trades=10**6)
        tr = r.trade_list
        for t in tr: t["sym"] = sym
        IS += [t for t in tr if t["entry_t"] < split_t]; o = [t for t in tr if t["entry_t"] >= split_t]; OOS += o
        per[sym] = stats(o)
        span = dict(start=time.strftime('%Y-%m-%d', time.gmtime(s.t[0])), split=time.strftime('%Y-%m-%d', time.gmtime(split_t)), end=time.strftime('%Y-%m-%d', time.gmtime(s.t[-1])))
    return dict(name=name, d=d, fee=fee, span=span, IS=stats(IS), OOS=stats(OOS), per=per,
                pos_syms=sum(1 for v in per.values() if v.get("n") and v["exp"] > 0))
if __name__ == "__main__":
    out = {}
    for name in sys.argv[1:] or CANDS:
        d = CANDS[name]
        a = evaluate(name, d); b = evaluate(name, d, fee=0.06)
        out[name] = {"base": a, "fee_x2": {"IS": b["IS"], "OOS": b["OOS"]}}
        print(name, a["span"], "\n  IS ", a["IS"], "\n  OOS", a["OOS"], "+syms", a["pos_syms"], "\n  OOS fee0.06%", b["OOS"], "\n  per", {k: (v.get("n"), v.get("exp")) for k, v in a["per"].items()}, flush=True)
    json.dump(out, open(f"{HERE}/finalists_{'_'.join(sys.argv[1:]) or 'all'}.json", "w"), default=str)
