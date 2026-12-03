import json, math, os, sys, glob
from collections import defaultdict
HERE = os.path.dirname(os.path.abspath(__file__))
TFS = ["15m", "1h", "4h"]

def comb(ds):
    o = {"n": 0, "w": 0, "gp": 0.0, "gl": 0.0, "sr": 0.0, "sr2": 0.0}
    for d in ds:
        for k in o: o[k] += d[k]
    return o

def met(a):
    n = a["n"]
    if not n: return {"n": 0, "pf": 0, "wr": 0, "exp": 0, "t": 0}
    m = a["sr"] / n
    var = max(a["sr2"] / n - m * m, 1e-12)
    return {"n": n, "pf": a["gp"] / a["gl"] if a["gl"] > 0 else 99, "wr": a["w"] / n * 100, "exp": m,
            "t": m / math.sqrt(var) * math.sqrt(n), "tot": a["sr"]}

def load(tf):
    data = {}
    for f in glob.glob(f"{HERE}/results/{tf}_*.json"):
        r = json.load(open(f)); data[r["sym"]] = r
    return data

if __name__ == "__main__":
    out = {}
    for tf in TFS:
        data = load(tf)
        syms = sorted(data)
        keys = list(next(iter(data.values()))["res"])
        rows = []
        for k in keys:
            per = {s: data[s]["res"].get(k) for s in syms if k in data[s]["res"]}
            IS = comb([p["is"] for p in per.values()])
            OA = comb([p["oa"] for p in per.values()]); OB = comb([p["ob"] for p in per.values()])
            OOS = comb([OA, OB])
            pos_is = sum(1 for p in per.values() if p["is"]["n"] >= 5 and p["is"]["sr"] > 0)
            pos_oos = sum(1 for p in per.values() if p["oa"]["n"] + p["ob"]["n"] >= 3 and p["oa"]["sr"] + p["ob"]["sr"] > 0)
            rows.append({"key": k, "is": met(IS), "oos": met(OOS), "oa": met(OA), "ob": met(OB), "pos_is": pos_is,
                         "pos_oos": pos_oos, "nsym": len(per),
                         "oos_by_sym": {s: met(comb([p["oa"], p["ob"]])) for s, p in per.items()}})
        out[tf] = rows
        # selection on IS only
        elig = [r for r in rows if r["is"]["n"] >= 150 and r["is"]["pf"] > 1.1 and r["is"]["exp"] > 0.03 and r["pos_is"] >= 6]
        elig.sort(key=lambda r: -r["is"]["t"])
        fam = {}
        for r in elig:
            f = "|".join(r["key"].split("|")[:2])
            fam.setdefault(f, r)
        short = list(fam.values())[:25]
        print(f"\n===== {tf}: {len(rows)} configs, {len(elig)} pass IS gates, {len(fam)} families; top-25 by IS t-stat =====")
        print(f"{'config':58s} {'IS n':>5} {'ISpf':>5} {'ISexp':>6} {'ISt':>5} {'+sym':>4} | {'OOSn':>5} {'OOSpf':>5} {'wr':>5} {'exp':>6} {'oaE':>6} {'obE':>6} {'+sym':>4}")
        for r in short:
            i, o = r["is"], r["oos"]
            print(f"{r['key']:58s} {i['n']:5d} {i['pf']:5.2f} {i['exp']:+6.3f} {i['t']:5.2f} {r['pos_is']:4d} | {o['n']:5d} {o['pf']:5.2f} {o['wr']:5.1f} {o['exp']:+6.3f} {r['oa']['exp']:+6.3f} {r['ob']['exp']:+6.3f} {r['pos_oos']:4d}")
        json.dump({"shortlist": short}, open(f"{HERE}/shortlist_{tf}.json", "w"))
        # how many configs positive OOS overall (multiple-testing context)
        oosp = [r for r in rows if r["oos"]["n"] >= 30]
        print("share of all configs with OOS exp>0 (n>=30):", round(sum(r['oos']['exp'] > 0 for r in oosp) / max(1, len(oosp)) * 100, 1), "%")
        print("share with IS exp>0 (n>=30):", round(sum(r['is']['exp'] > 0 for r in rows if r['is']['n']>=30) / max(1, sum(r['is']['n']>=30 for r in rows)) * 100, 1), "%")
    json.dump(out, open(f"{HERE}/all_rows.json", "w"))
