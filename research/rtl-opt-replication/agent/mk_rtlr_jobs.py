import json, glob
reg = json.load(open("/home/user/research/designs/rtlr/registry.json"))
R = "/tmp/ext/rtlscout/benchmarks/rtl_rewriter"; D = "/home/user/research/designs/rtlr"
jobs = []; port = 8820
for r in reg:
    c = r["case"]; comb = r["type"] == "combinational"; top = r["top"]
    orig = glob.glob(f"{D}/{c}/base/design.*")[0]
    inputs = {"original.v": orig, "tb.sv": f"{R}/{c}/tb.sv", "vectors.dat": f"{R}/{c}/vectors.dat"}
    if comb: inputs["wrap.v"] = f"{D}/{c}/base/wrap.v"
    src = open(orig).read()
    rst = "reset" if "reset" in src.split(");")[0] else None
    kind = "combinational" if comb else f"sequential, clock `clk`" + (f", reset `{rst}`" if rst else ", no reset")
    rule = ("the same outputs as the original for every input combination." if comb else
            "cycle-for-cycle the same outputs as the original for every input sequence" + (" starting from reset (the reset may be asserted at any time, so keep its behaviour, including whether it is synchronous or asynchronous)." if rst else " (there is no reset: outputs must match once the pipeline has been filled)."))
    extra = "- `inputs/tb.sv` + `inputs/vectors.dat`: a self-checking testbench (module `tb`) with stimulus captured from the original; it must still pass.\n"
    params = {"top": top, "kind": kind, "orig": "original.v", "equiv_rule": rule, "extra_inputs": extra,
              "objective": "Minimize the post-route standard-cell area of the logic. This is the case's published metric (RTLRewriter and RTLScout reduce Yosys cell count on it). Do not let the critical path grow by more than 10%.",
              "platform": "asap7", "synth_top": top + "_reg" if comb else top, "clock": "3.0", "margin": 4,
              "wrap_note": (f", with `inputs/wrap.v` around your module (a register on every input and output, clock `clk`, top `{top}_reg`); the wrapper flops are constant and are subtracted from the area" if comb else ""),
              "session": f"rtlr_{c}"}
    jobs.append({"run": f"rtlr_{c}", "inputs": inputs, "params": params, "budget": 4, "maxturns": 150, "port": port}); port += 1
json.dump(jobs, open("/home/user/research/agent/jobs_rtlr.json", "w"), indent=1)
print(len(jobs))
