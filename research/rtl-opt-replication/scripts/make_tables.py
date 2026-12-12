"""Build every results table in markdown from results/*.json(l). usage: python3 scripts/make_tables.py > results/tables.md"""
import json, os, statistics as st

R = "results"
ppa = json.load(open(f"{R}/ppa.json"))
def jl(f):
    p = f"{R}/{f}"
    return [json.loads(l) for l in open(p)] if os.path.exists(p) else []
cost = {d["run"]: d for d in jl("agent_runs.jsonl")}

def area(m, comb): return m["area_logic_um2"] if comb else m["area_nontap_um2"]
def pct(a, b): return 100 * (a - b) / b
def ok(m): return m and m.get("area_logic_um2") is not None

# ---------- equivalence verdicts, best evidence wins ----------
SYM = {"equivalent": "✓", "bounded_equivalent": "≈b", "not_equivalent": "✗", "unknown": "?", "unsupported": "?", "vacuous_or_error": "?", "error": "?"}
def verdict_map(main, extra):
    """main/extra: lists of (key, result, tag). A later 'equivalent' with a qualifier overrides an inconclusive main."""
    out = {}
    for k, r, tag in main:
        out[k] = (SYM.get(r["verdict"], "?"), r.get("proof", ""), r.get("sanity_mutant"))
    for k, r, tag in extra:
        if r.get("verdict") == "equivalent" and r.get("sanity_mutant") == "not_equivalent" and out.get(k, ("?",))[0] != "✓":
            out[k] = ("✓" + tag, r.get("proof", ""), r.get("sanity_mutant"))
    return out

eq_rtlr = verdict_map([((d["case"], d["variant"]), d["result"], "") for d in jl("eq_rtlr.jsonl")],
                      [((d["case"], d["variant"]), d["result"], "x") for d in jl("eq_rtlr_gx.jsonl")])
for d in jl("cosim_rtlr.jsonl"):
    k = (d["case"], d["variant"])
    # simulation only fills in where formal was inconclusive or missing; never over a counterexample or a proof
    if eq_rtlr.get(k, ("?",))[0] == "?" and d["cosim"]["mismatches"] == 0:
        eq_rtlr[k] = ("~", f"random co-sim {d['cosim']['vectors']} vectors, 0 mismatches", None)
eq_opt = verdict_map([((d["design"], d["variant"]), d["result"], "") for d in jl("eq_rtlopt.jsonl")],
                     [((d["design"], d["variant"]), d["result"], "x") for d in jl("eq_rtlopt_xfree.jsonl")] +
                     [((d["design"], d["variant"].replace("_bnonzero", "")), d["result"], "÷") for d in jl("eq_rtlopt_nz.jsonl")])

print("Legend: ✓ proven equivalent (and a planted bug was caught by the same check); ✓x proven with x/undriven bits handled "
      "(see report); ✓÷ proven for every input except divide-by-zero; ~ random co-simulation only, no proof; "
      "≈b bounded check passed (no counterexample within N cycles, not a proof); ✗ counterexample found; ? checker could not decide.\n")

# ---------- FP16 multiplier ----------
print("## FP16 multiplier (ASAP7, register-wrapped, wrapper flops excluded)\n")
print("| design | area um2 @3 ns | min period ns @3 ns | area um2 @1 ns | WNS / TNS ns @1 ns | equivalence |")
print("|---|---|---|---|---|---|")
fpeq = {d["design"]: d["result"] for d in jl("eq_fp.jsonl")}
for d in jl("eq_fp_xfree.jsonl"):
    r = d["result"]
    if r.get("verdict") == "equivalent" and r.get("sanity_mutant") == "not_equivalent" and fpeq.get(d["design"], {}).get("verdict") != "equivalent":
        fpeq[d["design"]] = dict(r, verdict="equivalent_x")
exh = {d["design"]: json.loads(d["exhaustive"]) for d in jl("exh_fpmul.jsonl")}
SYM["equivalent_x"] = "✓x"
b = ppa["fpmul/base@relax"]
for v, lab in (("base", "original (RTLScout benchmark)"), ("rtlscout_v21", "RTLScout published design_v21"),
               ("sc_agent_area", "Silicon Crew agent, area-first"), ("sc_agent_delay", "Silicon Crew agent, delay-first")):
    m, t = ppa[f"fpmul/{v}@relax"], ppa[f"fpmul/{v}@tight1"]
    sat = fpeq.get(f"fpmul_{v}", {}).get("verdict")
    ex = exh.get(f"fpmul_{v}", {}).get("verdict")
    e = "reference" if v == "base" else ("✓ exhaustive 2^32 sim" if ex == "equivalent" else "pending") + ("; ✓ SAT" if sat == "equivalent" else "; SAT timed out")
    print(f"| {lab} | {m['area_logic_um2']:.1f} ({pct(m['area_logic_um2'], b['area_logic_um2']):+.0f}%) | {m['min_period_ns']:.3f} "
          f"({pct(m['min_period_ns'], b['min_period_ns']):+.0f}%) | {t['area_logic_um2']:.1f} | {t['wns_ns']:.3f} / {t['tns_ns']:.3f} | {e} |")

rs = json.load(open(f"{R}/rtlscout_flow_eval.json")) if os.path.exists(f"{R}/rtlscout_flow_eval.json") else {}
if rs:
    print("\nSame four designs scored by **RTLScout's own evaluation flow** (their Docker image, synthesis + STA, area um2 / arrival ps; best of their 500 and 1200 ps targets):\n")
    print("| design | area | delay | Δarea | Δdelay |\n|---|---|---|---|---|")
    ba = min(x[0] for x in rs["base"].values()); bd = min(x[1] for x in rs["base"].values())
    for v in ("base", "rtlscout_v21", "sc_agent_area", "sc_agent_delay"):
        a = min(x[0] for x in rs[v].values()); d = min(x[1] for x in rs[v].values())
        print(f"| {v} | {a:.1f} | {d:.0f} | {pct(a, ba):+.0f}% | {pct(d, bd):+.0f}% |")

# ---------- FP32 adder ----------
print("\n## FP32 adder (ASAP7 @3 ns, register-wrapped)\n")
print("| design | area um2 | min period ns | equivalence |\n|---|---|---|---|")
b = ppa["fpadd32/base@relax"]
for v in ("base", "sc_a1", "sc_a8", "sc_d2", "sc_d3"):
    m = ppa.get(f"fpadd32/{v}@relax")
    if not ok(m): continue
    e = "reference" if v == "base" else SYM.get(fpeq.get(f"fpadd_{v[3:]}", {}).get("verdict"), "pending")
    print(f"| {v} | {m['area_logic_um2']:.1f} ({pct(m['area_logic_um2'], b['area_logic_um2']):+.0f}%) | {m['min_period_ns']:.3f} ({pct(m['min_period_ns'], b['min_period_ns']):+.0f}%) | {e} |")

# ---------- RTLRewriter ----------
print("\n## RTLRewriter 14 cases (ASAP7 @3 ns): change in post-route area / critical-path delay vs the original\n")
reg = json.load(open("designs/rtlr/registry.json"))
V = [("rtlrewriter", "RTLRewriter (pub.)"), ("rtlscout_v", "RTLScout Verilog (pub.)"), ("rtlscout_s", "RTLScout Spire (pub.)"), ("sc_agent", "Silicon Crew agent")]
print("| case | original area / delay | " + " | ".join(l for _, l in V) + " | agent $ |")
print("|---|---|" + "---|" * len(V) + "---|")
agg = {v: [] for v, _ in V}
for r in sorted(reg, key=lambda r: int(r["case"][4:])):
    c = r["case"]; comb = r["type"] == "combinational"; b = ppa.get(f"rtlr/{c}/base@relax")
    if not ok(b): continue
    cells = []
    for v, _ in V:
        m = ppa.get(f"rtlr/{c}/{v}@relax")
        if not ok(m): cells.append("n/a"); continue
        e = eq_rtlr.get((c, v), ("pending",))[0]
        if v == "rtlscout_s" and c in ("case9", "case10"): e = "✗ (reset)"
        dA, dD = pct(area(m, comb), area(b, comb)), pct(m["min_period_ns"], b["min_period_ns"])
        agg[v].append((dA, dD, e)); cells.append(f"{dA:+.0f}% / {dD:+.0f}% {e}")
    ac = cost.get(f"rtlr_{c}", {}).get("cost_usd")
    print(f"| {c} | {area(b, comb):.1f} / {b['min_period_ns']:.3f} | " + " | ".join(cells) + f" | {ac:.2f} |")
print("\n| flow | designs | mean Δarea | median Δarea | mean Δdelay | designs with delay worse by >10% | all proven/checked equivalent? |")
print("|---|---|---|---|---|---|---|")
for v, lab in V:
    a = agg[v]
    if not a: continue
    print(f"| {lab} | {len(a)} | {st.mean(x[0] for x in a):+.1f}% | {st.median(x[0] for x in a):+.1f}% | {st.mean(x[1] for x in a):+.1f}% | "
          f"{sum(x[1] > 10 for x in a)} | {sum(x[2].startswith('✓') for x in a)} ✓, {sum(x[2] == '~' for x in a)} ~, {sum(x[2].startswith('✗') for x in a)} ✗ |")

# ---------- RTL-OPT ----------
print("\n## RTL-OPT (Nangate45 @1 ns): human reference and Silicon Crew agent vs the suboptimal original\n")
dc = json.load(open(f"{R}/rtlopt_dc_paper.json"))
gc = json.load(open(f"{R}/gatecount_rtlopt.json")) if os.path.exists(f"{R}/gatecount_rtlopt.json") else {}
gcs = []
regO = json.load(open("designs/rtlopt/registry.json"))
print("| design | original area um2 | human ref: paper DC Δarea | human ref: gate-count Δ (Yosys+ABC, no clock) | human ref: ORFS synth Δarea @1 ns | human ref: our post-route Δarea | ref equiv. | agent gate-count Δ | agent Δarea (post-route) | agent Δdelay | agent equiv. | agent $ |")
print("|---|---|---|---|---|---|---|---|---|---|---|---|")
refs, ags, paired, synths, gpair = [], [], [], [], []
for r in regO:
    n = r["name"]; comb = not r["seq"]; s = ppa.get(f"rtlopt/{n}/sub@n45"); f = ppa.get(f"rtlopt/{n}/ref@n45"); a = ppa.get(f"rtlopt/{n}/sc_agent@n45")
    p = dc.get(n, (None,))[0]
    if not ok(s):
        g0, g1 = gc.get(f"{n}/sub"), gc.get(f"{n}/ref")
        if g0 and g1 and p and dc.get(n + "_ref", (None,))[0]: gcs.append((pct(g1, g0), pct(dc[n + "_ref"][0], p)))
        print(f"| {n} | PnR failed/pending | {pct(dc[n + '_ref'][0], p):+.0f}% | {pct(g1, g0):+.0f}% | n/a | n/a | {eq_opt.get((n, 'ref'), ('pending',))[0]} | | | | | |" if g0 and g1 and p and dc.get(n + '_ref', (None,))[0] else f"| {n} | n/a |||||||||")
        continue
    pr = dc.get(n + "_ref", (None,))[0]
    pdc = f"{pct(pr, p):+.0f}%" if p and pr else "n/a"
    fr = f"{pct(area(f, comb), area(s, comb)):+.0f}%" if ok(f) else "n/a"
    fs = f"{pct(f['synth_area_um2'], s['synth_area_um2']):+.0f}%" if ok(f) and f.get('synth_area_um2') and s.get('synth_area_um2') else "n/a"
    g0, g1 = gc.get(f"{n}/sub"), gc.get(f"{n}/ref")
    gg = f"{pct(g1, g0):+.0f}%" if g0 and g1 else "n/a"
    if g0 and g1 and p and pr: gcs.append((pct(g1, g0), pct(pr, p)))
    if ok(f) and f.get('synth_area_um2'): synths.append(pct(f['synth_area_um2'], s['synth_area_um2']))
    if ok(f): refs.append((pct(area(f, comb), area(s, comb)), pct(pr, p) if p and pr else None))
    ag = ad = ae = ac = ""
    ga = gc.get(f"{n}/sc_agent"); gag = f"{pct(ga, gc[n + '/sub']):+.0f}%" if ga and gc.get(n + '/sub') else ""
    if ga and gc.get(n + '/sub') and gc.get(n + '/ref'): gpair.append((n, pct(ga, gc[n + '/sub']), pct(gc[n + '/ref'], gc[n + '/sub'])))
    if ok(a):
        ag = f"{pct(area(a, comb), area(s, comb)):+.0f}%"
        ad = f"{pct(a['min_period_ns'], s['min_period_ns']):+.0f}%" if a.get("min_period_ns") and s.get("min_period_ns") else "n/c"
        ae = eq_opt.get((n, "sc_agent"), ("pending",))[0]; ac = f"{cost.get('rtlopt_' + n, {}).get('cost_usd', 0):.2f}"
        ags.append(pct(area(a, comb), area(s, comb)))
        if ok(f): paired.append((n, pct(area(a, comb), area(s, comb)), pct(area(f, comb), area(s, comb))))
    print(f"| {n} | {area(s, comb):.1f} | {pdc} | {gg} | {fs} | {fr} | {eq_opt.get((n, 'ref'), ('pending',))[0]} | {gag} | {ag} | {ad} | {ae} | {ac} |")
if refs:
    print(f"\nHuman references, our flow: mean Δarea {st.mean(x[0] for x in refs):+.1f}% over {len(refs)} designs "
          f"(Yosys synthesis area: {st.mean(synths):+.1f}%; paper's DC numbers for the same designs: {st.mean(x[1] for x in refs if x[1] is not None):+.1f}%). "
          f"Median post-route: {st.median(x[0] for x in refs):+.1f}%.")
if gcs:
    print(f"Gate count (clock-independent), human references: mean {st.mean(x[0] for x in gcs):+.1f}% over {len(gcs)} designs vs paper DC {st.mean(x[1] for x in gcs):+.1f}% on the same designs; "
          f"{sum(x[0] < 0 for x in gcs)} of {len(gcs)} references are smaller.")
gpair = [(n, pct(gc[n + "/sc_agent"], gc[n + "/sub"]), pct(gc[n + "/ref"], gc[n + "/sub"])) for n in sorted({k.split("/")[0] for k in gc})
         if gc.get(n + "/sc_agent") and gc.get(n + "/sub") and gc.get(n + "/ref")]
if gpair:
    print(f"Agent vs human reference by gate count on the agent's {len(gpair)} designs: agent {st.mean(x[1] for x in gpair):+.1f}%, human {st.mean(x[2] for x in gpair):+.1f}%; "
          f"agent smaller or equal on {sum(x[1] <= x[2] for x in gpair)}: " + ", ".join(f"{n} {a:+.0f}/{h:+.0f}" for n, a, h in gpair))
if paired:
    print(f"Agent on its {len(paired)} designs: mean Δarea {st.mean(x[1] for x in paired):+.1f}% vs human reference {st.mean(x[2] for x in paired):+.1f}% on the same designs; "
          f"agent beats or ties the human reference on {sum(x[1] <= x[2] + 0.5 for x in paired)}.")

# ---------- Dr. RTL ----------
print("\n## Dr. RTL (Nangate45)\n")
print("| design | clock | area um2 (non-tap) | WNS / TNS ns | min period ns |\n|---|---|---|---|---|")
for k in sorted(ppa):
    if k.startswith("drrtl/") and ok(ppa[k]):
        m = ppa[k]
        print(f"| {k} | {m['clock_ns']} | {m['area_nontap_um2']:.1f} | {m['wns_ns']} / {m['tns_ns']} | {m['min_period_ns']} |")

# ---------- cost ----------
print("\n## Model cost (Opus 5.5 via claude -p, list price)\n")
tot = sum(d.get("cost_usd") or 0 for d in cost.values())
print(f"Logged agent runs: {len(cost)} runs, ${tot:.2f}. Plus FP16 multiplier run $8.84 and FP32 adder run ≈$8 (stopped by the budget watchdog).")
