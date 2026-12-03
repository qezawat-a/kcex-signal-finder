import json, statistics as st
rows = json.load(open('all_rows.json'))
for tf in ["15m","1h","4h"]:
    fam = {}
    for r in rows[tf]:
        f = "|".join(r["key"].split("|")[:2]); fam.setdefault(f, []).append(r)
    out = []
    for f, rs in fam.items():
        rs2 = [r for r in rs if r["is"]["n"] >= 100 and r["oos"]["n"] >= 30]
        if len(rs2) < 10: continue
        mi = st.median(r["is"]["exp"] for r in rs2); mo = st.median(r["oos"]["exp"] for r in rs2)
        both = sum(1 for r in rs2 if r["is"]["exp"] > 0 and r["oos"]["exp"] > 0) / len(rs2)
        out.append((f, len(rs2), mi, mo, both))
    out.sort(key=lambda x: -min(x[2], x[3]))
    print("====", tf)
    for x in out[:15]: print(f"{x[0]:50s} n={x[1]:3d} medIS={x[2]:+.3f} medOOS={x[3]:+.3f} bothPos={x[4]*100:.0f}%")
