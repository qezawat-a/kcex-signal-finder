import json, sys
import harness, finalists
from finalists import CANDS, evaluate
finalists.SYMBOLS[:] = ["ADA", "AVAX", "LTC", "DOT", "TRX", "BCH", "NEAR", "APT"]
out = {}
for name in sys.argv[1:]:
    a = evaluate(name, CANDS[name])
    out[name] = a
    print(name, "\n  full-period IS", a["IS"], "\n  OOS", a["OOS"], "+syms", a["pos_syms"], "/8", flush=True)
json.dump(out, open(f"holdout_syms_{'_'.join(sys.argv[1:])}.json", "w"), default=str)
