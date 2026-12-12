"""Open equivalence check of a rewrite against its reference, inside the sc-eqy image (Yosys 0.68 + EQY + SBY).
usage: equiv.py --gold g1.v[,g2.v] --gate r1.v[,r2.v] --top TOP [--gate-top TOP2] [--mode auto|comb|eqy|seq] [--depth N] [--reset rst] [--reset-active 1] --out DIR
Prints one JSON line: {"verdict": "equivalent"|"not_equivalent"|"unknown", "proof": "combinational"|"sequential-unbounded"|"sequential-bounded(N)"|..., ...}
comb : yosys miter -equiv -flatten + sat -prove (complete for combinational logic, all 2^n inputs)
eqy  : EQY with sby strategy (unbounded, assumes matched register correspondence)
seq  : SBY miter from reset: abc pdr (unbounded from reset) then bmc fallback (bounded)"""
import argparse, json, os, shutil, subprocess, sys, time
ap = argparse.ArgumentParser()
ap.add_argument("--gold"); ap.add_argument("--gate"); ap.add_argument("--top"); ap.add_argument("--gate-top")
ap.add_argument("--mode", default="auto"); ap.add_argument("--depth", type=int, default=24)
ap.add_argument("--reset", default=""); ap.add_argument("--reset-active", type=int, default=1)
ap.add_argument("--reset-init-only", action="store_true"); ap.add_argument("--warmup", type=int, default=1); ap.add_argument("--no-sanity", action="store_true"); ap.add_argument("--ignore-gold-x", action="store_true"); ap.add_argument("--no-selfcheck", action="store_true"); ap.add_argument("--x-free", action="store_true"); ap.add_argument("--out"); ap.add_argument("--timeout", type=int, default=3600)
a = ap.parse_args()
gate_top = a.gate_top or a.top
out = os.path.abspath(a.out); shutil.rmtree(out, ignore_errors=True); os.makedirs(out + "/gold"); os.makedirs(out + "/gate")
gold = [shutil.copy(f, out + "/gold/") for f in a.gold.split(",")]
gate = [shutil.copy(f, out + "/gate/") for f in a.gate.split(",")]
rel = lambda fs: " ".join("/w/" + os.path.relpath(f, out) for f in fs)
def docker(cmd, timeout):
    t = time.time()
    p = subprocess.run(["docker", "run", "--rm", "-v", f"{out}:/w", "-w", "/w", "sc-eqy", "bash", "-c", cmd],
                       capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout + p.stderr, round(time.time() - t, 1)
def read(fs, top, tag):
    return f"read_verilog -sv -defer {rel(fs)}; hierarchy -top {top}; proc; flatten; opt_clean; rename {top} {tag}"
def is_seq():
    rc, log, _ = docker(f"yosys -q -p '{read(gold,a.top,'gold')}; select -assert-none t:$dff t:$adff t:$sdff t:$dffe t:$adffe t:$sdffe t:$sdffce t:$aldff t:$dffsr t:$dlatch t:$mem t:$mem_v2' ", 600)
    return rc != 0
res = {"top": a.top}
def make_mutant():
    """Copy of the gate with output bit 0 of its first output inverted: the check must refute it."""
    import json as _j, re as _re
    rc, _, _ = docker(f"yosys -q -p '{read(gate, gate_top, gate_top)}; write_json /w/ports.json'", 600)
    ports = _j.load(open(out + "/ports.json"))["modules"][gate_top]["ports"]
    outs = [n for n, p in ports.items() if p["direction"] == "output"]
    os.makedirs(out + "/mut", exist_ok=True)
    for f in gate:
        t = open(f).read()
        t = _re.sub(r"\bmodule\s+" + _re.escape(gate_top) + r"\b", "module " + gate_top + "__inner", t)
        open(out + "/mut/" + os.path.basename(f), "w").write(t)
    decl = ",\n".join(f"  {p['direction']} [{len(p['bits'])-1}:0] {n}" for n, p in ports.items())
    o = outs[0]; w = len(ports[o]["bits"])
    conns = ", ".join(f".{n}({n + '_i' if n == o else n})" for n in ports)
    body = f"module {gate_top}(\n{decl});\n  wire [{w-1}:0] {o}_i;\n  {gate_top}__inner u({conns});\n  assign {o} = {o}_i ^ {w}'d1;\nendmodule\n"
    open(out + "/mut/zz_mut_wrap.v", "w").write(body)
    return [out + "/mut/" + os.path.basename(f) for f in gate] + [out + "/mut/zz_mut_wrap.v"]

mode = a.mode
if mode == "auto": mode = "seq" if is_seq() else "comb"
res["design_kind"] = "sequential" if mode in ("seq", "eqy") else "combinational"
if mode == "comb":
    # miter -> AIG -> ABC iprove (SAT sweeping/fraiging); complete for combinational logic
    ys = f"{read(gold,a.top,'gold')}; design -stash g; {read(gate,gate_top,'gate')}; design -copy-from g -as gold gold; miter -equiv -flatten gold gate miter; hierarchy -top miter; {'setundef -undriven -anyseq; setundef -anyseq; ' if a.x_free else ''}techmap; opt -fast; aigmap; write_aiger -zinit miter.aig"
    if a.ignore_gold_x:
        # x in the original = don't care. Elaborate the original twice (x->0 and x->1); an output bit is
        # only compared where both agree, i.e. where it does not depend on an x. (miter -ignore_gold_x
        # was tried and is vacuous after opt, see sanity mutant.)
        import json as _j
        docker(f"yosys -q -p '{read(gate, gate_top, gate_top)}; write_json /w/ports.json'", 600)
        ports = _j.load(open(out + "/ports.json"))["modules"][gate_top]["ports"]
        ins = [n for n, q in ports.items() if q["direction"] == "input"]; outs = [n for n, q in ports.items() if q["direction"] == "output"]
        W = lambda n: len(ports[n]["bits"])
        v = "module xtop(" + ", ".join(f"input [{W(n)-1}:0] {n}" for n in ins) + ", output trigger);\n"
        for t in ("g0", "g1", "gt"):
            v += "".join(f"  wire [{W(n)-1}:0] {t}_{n};\n" for n in outs)
        for m, t in (("gold0", "g0"), ("gold1", "g1"), ("gate", "gt")):
            v += f"  {m} u_{t}(" + ", ".join([f".{n}({n})" for n in ins] + [f".{n}({t}_{n})" for n in outs]) + ");\n"
        v += "  assign trigger = |{" + ", ".join(f"((g0_{n} ~^ g1_{n}) & (g0_{n} ^ gt_{n}))" for n in outs) + "};\nendmodule\n"
        open(out + "/xtop.v", "w").write(v)
        ys = (f"{read(gold,a.top,'gold0')}; setundef -zero; design -stash a; {read(gold,a.top,'gold1')}; setundef -one; design -stash b; "
              f"{read(gate,gate_top,'gate')}; setundef -zero; design -copy-from a -as gold0 gold0; design -copy-from b -as gold1 gold1; "
              f"read_verilog /w/xtop.v; hierarchy -top xtop; flatten; techmap; opt -fast; aigmap; write_aiger -zinit miter.aig")
    open(out + "/comb.ys", "w").write(ys.replace("; ", "\n"))
    rc, log, dt = docker(f"yosys -q -s comb.ys > comb.log 2>&1; timeout {a.timeout} yosys-abc -c 'read miter.aig; strash; print_stats; iprove' >> comb.log 2>&1; echo rc=$?; tail -5 comb.log", a.timeout + 120)
    verdict = "equivalent" if "UNSATISFIABLE" in log else ("not_equivalent" if "SATISFIABLE" in log else "unknown")
    res.update(verdict=verdict, proof="combinational (miter + ABC iprove SAT sweeping over all inputs, complete)", seconds=dt, log=out + "/comb.log")
elif mode == "eqy":
    cfg = f"[options]\n\n[gold]\nread_verilog -sv {rel(gold)}\nprep -top {a.top}\n\n[gate]\nread_verilog -sv {rel(gate)}\nprep -top {gate_top}\n\n[strategy sby]\nuse sby\ndepth {a.depth}\nengine smtbmc z3\n"
    open(out + "/eq.eqy", "w").write(cfg)
    rc, log, dt = docker("eqy -f eq.eqy > eqy.log 2>&1; echo rc=$?; tail -30 eqy.log", a.timeout)
    res.update(verdict="equivalent" if "PASS" in log and rc == 0 and "rc=0" in log else ("not_equivalent" if "FAIL" in log else "unknown"),
               proof="sequential-unbounded under EQY register matching (sby k-induction per partition)", seconds=dt, log=out + "/eqy.log")
else:
    # miter from a common reset: hold reset for the first cycle, then free inputs
    rst = a.reset
    assume = ""
    if rst:
        lvl = "1'b1" if a.reset_active else "1'b0"
        assume = f"  reg init = 1; always @(posedge clk) init <= 0;\n  always @(*) if (init) assume(in_{rst} == {lvl});\n" + (f"  always @(*) if (!init) assume(in_{rst} != {lvl});\n" if a.reset_init_only else "")
    # build the miter in yosys and wrap a formal property
    ys = f"""{read(gold,a.top,'gold')}
design -stash g
{read(gate,gate_top,'gate')}
design -copy-from g -as gold gold
miter -equiv -flatten -make_outputs gold gate miter
hierarchy -top miter
write_verilog -noattr miter.v
""".replace("; ", "\n")
    open(out + "/mk.ys", "w").write(ys)
    rc, log, dt0 = docker("yosys -q -s mk.ys > mk.log 2>&1; echo rc=$?", 600)
    ports = subprocess.run(["grep", "-oE", r"input (\[[0-9:]+\] )?in_[A-Za-z0-9_]+", out + "/miter.v"], capture_output=True, text=True).stdout
    clk = "in_clk" if "in_clk" in ports else [p.split()[-1] for p in ports.splitlines() if "clk" in p][0]
    plist = [p.split()[-1] for p in ports.splitlines()]
    decl = "\n".join(f"  (* anyseq *) wire {('['+p.split('[')[1].split(']')[0]+'] ') if '[' in p else ''}{p.split()[-1]};" for p in ports.splitlines() if p.split()[-1] != clk)
    conns = ", ".join(f".{p}({p})" for p in plist) + ", .trigger(trigger)"
    assume = assume.replace("posedge clk", f"posedge {clk}")
    top = f"module chk(input {clk});\n{decl}\n  wire trigger;\n  miter m({conns});\n{assume}  reg [7:0] cyc = 0; always @(posedge {clk}) if (cyc < 8'd{a.warmup}) cyc <= cyc + 1;\n  always @(*) if (cyc >= 8'd{a.warmup}) assert(!trigger);\nendmodule\n"
    open(out + "/chk.sv", "w").write(top)
    for eng, kind in (("abc pdr", f"sequential-unbounded (PDR/IC3) from {'reset' if rst else 'any state after '+str(a.warmup)+'-cycle flush'}"), ("smtbmc z3", f"sequential-bounded({a.depth} cycles from {'reset' if rst else 'any state after flush'})")):
        modeline = "prove" if eng == "abc pdr" else "bmc"
        sby = f"[options]\nmode {modeline}\ndepth {a.depth}\nmulticlock off\naigsmt z3\n\n[engines]\n{eng}\n\n[script]\nread_verilog miter.v\nread_verilog -formal chk.sv\nprep -top chk\n\n[files]\nmiter.v\nchk.sv\n"
        name = "pdr" if eng == "abc pdr" else "bmc"
        open(out + f"/{name}.sby", "w").write(sby)
        rc, log, dt = docker(f"timeout {a.timeout} sby -f {name}.sby > {name}.log 2>&1; echo rc=$?; tail -15 {name}.log", a.timeout + 60)
        if "DONE (PASS" in log:
            res.update(verdict="equivalent" if eng == "abc pdr" else "bounded_equivalent", proof=kind, seconds=dt, log=out + f"/{name}.log"); break
        if "DONE (FAIL" in log:
            res.update(verdict="not_equivalent", proof=kind, seconds=dt, log=out + f"/{name}.log", note="counterexample trace in " + name); break
        res.update(verdict="unknown", proof=kind + " inconclusive", seconds=dt, log=out + f"/{name}.log")
if mode == "seq" and not a.no_selfcheck and not a.no_sanity and res.get("verdict") == "not_equivalent":
    # the original against itself must pass; if not, the formal model of this design is not deterministic
    # (typically latches inferred from always @(*)), so a counterexample means nothing
    cmd = [sys.executable, os.path.abspath(__file__), "--gold", a.gold, "--gate", a.gold, "--top", a.top, "--mode", mode, "--depth", str(a.depth),
           "--warmup", str(a.warmup), "--out", out + "_self", "--timeout", str(a.timeout), "--no-sanity", "--no-selfcheck"]
    if a.reset: cmd += ["--reset", a.reset, "--reset-active", str(a.reset_active)]
    if a.reset_init_only: cmd += ["--reset-init-only"]
    p = subprocess.run(cmd, capture_output=True, text=True)
    try: sv = json.loads(p.stdout.strip().splitlines()[-1]).get("verdict")
    except Exception: sv = "error"
    res["self_check"] = sv
    if sv != "equivalent":
        res["verdict"] = "unsupported"; res["note"] = "the original is not equivalent to itself under this formal model (latches / nondeterminism); counterexample is meaningless"
if not a.no_sanity and res.get("verdict") in ("equivalent", "bounded_equivalent"):
    mfiles = make_mutant()
    cmd = [sys.executable, os.path.abspath(__file__), "--gold", a.gold, "--gate", ",".join(mfiles), "--top", a.top, "--gate-top", gate_top,
           "--mode", mode, "--depth", str(a.depth), "--warmup", str(a.warmup), "--out", out + "_sanity", "--timeout", str(a.timeout), "--no-sanity"]
    if a.reset: cmd += ["--reset", a.reset, "--reset-active", str(a.reset_active)]
    if a.reset_init_only: cmd += ["--reset-init-only"]
    if a.ignore_gold_x: cmd += ["--ignore-gold-x"]
    if a.x_free: cmd += ["--x-free"]
    p = subprocess.run(cmd, capture_output=True, text=True)
    try: sr = json.loads(p.stdout.strip().splitlines()[-1])
    except Exception: sr = {"verdict": "error", "err": (p.stdout + p.stderr)[-300:]}
    res["sanity_mutant"] = sr.get("verdict")
    if a.x_free: res["proof"] += "; every x/z/undriven bit (either side) replaced by a free input: holds for ANY value it takes"
    if a.ignore_gold_x: res["proof"] += "; x in the original treated as don't-care (compared only where x->0 and x->1 elaborations agree)"
    if sr.get("verdict") != "not_equivalent":
        res["verdict"] = "vacuous_or_error"; res["note"] = "a deliberately broken copy of the gate was not refuted, so this proof is not trusted"
print(json.dumps(res))
