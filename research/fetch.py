import asyncio, json, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from kcex_agent.data.kcex import KcexSource
import os as _o
DAYS = {k: v for k, v in {'15m': 365, '1h': 730, '4h': 1095}.items() if k in _o.environ.get('TFS', '15m,1h,4h').split(',')}
async def main(syms):
    s = KcexSource()
    now = int(time.time()) // 3600 * 3600
    for sym in syms:
        for tf, d in DAYS.items():
            fn = f'data/{sym}_{tf}.json'
            if os.path.exists(fn):
                continue
            ks = await s.klines(f'{sym}_USDT', tf, limit=0, start=now - d * 86400, end=now)
            json.dump([[k.t, k.o, k.h, k.l, k.c, k.v, k.q] for k in ks], open(fn, 'w'))
            print(sym, tf, len(ks), time.strftime('%Y-%m-%d', time.gmtime(ks[0].t)) if ks else None, flush=True)
asyncio.run(main(sys.argv[1:]))
