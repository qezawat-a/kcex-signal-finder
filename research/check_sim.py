import json, sys
from harness import *
from kcex_agent.backtest import run_backtest
from kcex_agent.strategies import Strategy
rows = json.load(open('data/BTC_1h.json'))[-6000:]
ks = [SimpleNamespace(t=r[0], o=r[1], h=r[2], l=r[3], c=r[4], v=r[5], q=r[6]) for r in rows]
bad = 0
for name in ["ema_9_21", "st_10_3", "rsi_30_70", "builtin_bb_breakout", "donch_20"]:
    for ex in [(1.5, (1.5, 3.0), "tp1", 48), (1.0, (2.0, 4.0), "partial", 96), (2.0, (1.0, 2.0), "partial", 48)]:
        for htf in [False, True]:
            lg, sh = ENTRIES[name]
            st = Strategy(name="x", long=lg, short=sh, sl_atr=ex[0], tp_atr=list(ex[1]), max_bars=ex[3],
                          htf="4h" if htf else "", htf_long="close > ema(50)" if htf else "", htf_short="close < ema(50)" if htf else "")
            r = run_backtest(ks, st, mode=ex[2], fee_pct=0.03, keep_trades=100000)
            s = Series(ks); cx = Ctx(s)
            L, S = bool_arrays(s, "1h", lg, sh)
            if htf:
                fl, fs = filter_arrays(s, "1h", FILTERS["htf_ema50"])
                L = [a and b for a, b in zip(L, fl)]; S = [a and b for a, b in zip(S, fs)]
            tr = simulate(cx, signal_list(L, S, min(st.warmup(), len(ks) - 2)), *ex, fee_pct=0.03)
            a = [round(t["r"], 9) for t in r.trade_list]; b = [round(t[2], 9) for t in tr]
            ok = a == b
            bad += not ok
            print(name, ex, htf, r.trades, len(tr), "OK" if ok else "MISMATCH")
print("bad", bad)
