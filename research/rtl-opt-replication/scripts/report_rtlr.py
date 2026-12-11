"""RTLRewriter table: published cell-count gains vs post-PnR area/delay gains on Silicon Crew's ASAP7 flow."""
import json, glob
reg = json.load(open("designs/rtlr/registry.json")); ppa = json.load(open("results/ppa.json"))
cases = json.load(open("/tmp/ext/rtlscout/benchmarks/rtl_rewriter/rewriter_cases.json"))["cases"]
paper = {c["case_id"]: c for c in cases}
# RTLScout paper Table 4 (Yosys cells): RTLR, Verilog P2, Spire P2; bases from rewriter_cases reproduced
T4 = {1:(14,10,10),2:(11475,11262,8499),3:(974,653,426),4:(1213,823,556),5:(49,23,37),6:(129,115,114),7:(354,255,240),8:(370,370,337),9:(32,39,15),10:(42,36,6),11:(24,24,24),12:(14674,14454,10861),13:(1,1,1),14:(2,2,2)}
BASEC = {1:18,2:11824,3:1220,4:1462,5:49,6:129,7:403,8:370,9:40,10:56,11:24,12:14960,13:1,14:3}
eq = {}
for l in open("results/eq_rtlr.jsonl"):
    d = json.loads(l); eq[(d["case"], d["variant"])] = d["result"]
cost = {}
for l in open("results/agent_runs.jsonl"):
    d = json.loads(l); cost[d["run"]] = d
def area(m, comb): return m["area_logic_um2"] if comb else m["area_nontap_um2"]
rows = []; V = ["rtlrewriter", "rtlscout_v", "rtlscout_s", "sc_agent"]
print("| case | base area um2 / delay ns | " + " | ".join(f"{v}: dA% / dD% (pub. cells d%) [eq]" for v in V) + " | agent $ |")
print("|---|---|" + "---|" * len(V) + "---|")
agg = {v: [] for v in V}
for r in sorted(reg, key=lambda r: int(r["case"][4:])):
    c = r["case"]; n = int(c[4:]); comb = r["type"] == "combinational"
    b = ppa.get(f"rtlr/{c}/base@relax")
    if not b or "area_logic_um2" not in b: continue
    base_cells = BASEC[n]
    pub = {"rtlrewriter": T4[n][0], "rtlscout_v": T4[n][1], "rtlscout_s": T4[n][2], "sc_agent": None}
    cells = []
    for v in V:
        m = ppa.get(f"rtlr/{c}/{v}@relax")
        e = eq.get((c, v), {}).get("verdict", "-")
        e = {"equivalent": "✓", "not_equivalent": "✗", "-": "-"}.get(e, "?")
        if c in ("case9", "case10") and v == "rtlscout_s": e = "✗*"
        p = f"{100*(pub[v]-base_cells)/base_cells:+.0f}" if pub[v] is not None else "n/a"
        if not m or "area_logic_um2" not in m: cells.append(f"pending ({p}) [{e}]"); continue
        dA = 100 * (area(m, comb) - area(b, comb)) / area(b, comb); dD = 100 * (m["min_period_ns"] - b["min_period_ns"]) / b["min_period_ns"]
        agg[v].append((dA, dD, e))
        cells.append(f"{dA:+.1f} / {dD:+.1f} ({p}) [{e}]")
    ac = cost.get(f"rtlr_{c}", {}).get("cost_usd")
    print(f"| {c} | {area(b, comb):.1f} / {b['min_period_ns']:.3f} | " + " | ".join(cells) + f" | {ac:.2f} |" if ac else f"| {c} | {area(b, comb):.1f} / {b['min_period_ns']:.3f} | " + " | ".join(cells) + " | - |")
for v, a in agg.items():
    if a: print(v, "n=%d mean dA %.1f%% mean dD %.1f%%" % (len(a), sum(x[0] for x in a)/len(a), sum(x[1] for x in a)/len(a)))
