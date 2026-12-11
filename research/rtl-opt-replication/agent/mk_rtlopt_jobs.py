import json, glob, os
reg = json.load(open("/home/user/research/designs/rtlopt/registry.json")); D = "/home/user/research/designs/rtlopt"
jobs = []; port = 8850
for r in reg:
    d = r["name"]; top = r["top"]; comb = not r["seq"]
    if d == "mux_encode": continue
    orig = glob.glob(f"{D}/{d}/sub/design.*")[0]; ext = os.path.splitext(orig)[1]
    inputs = {"original" + ext: orig}
    if comb: inputs["wrap.v"] = f"{D}/{d}/sub/wrap.v"
    rst = r.get("reset")
    kind = "combinational" if comb else "sequential, clock `clk`" + (f", reset `{rst[0]}` (active {'high' if rst[1] else 'low'})" if rst else ", no reset")
    rule = ("the same outputs as the original for every input combination." if comb else
            "cycle-for-cycle the same outputs as the original for every input sequence" + (" starting from reset (keep the reset behaviour)." if rst else " (there is no reset: outputs must match once the pipeline has been filled; keep the same latency)."))
    params = {"top": top, "kind": kind, "orig": "original" + ext, "equiv_rule": rule,
              "extra_inputs": "- No testbench is provided; write your own checks.\n",
              "objective": "Improve power, performance and area (PPA): reduce post-route standard-cell area and power without making timing worse (WNS/TNS at the 1.0 ns clock must not degrade). This block comes from the RTL-OPT benchmark: it was written to be suboptimal in a way that logic synthesis alone does not fix, and an expert rewrite exists.",
              "platform": "nangate45", "synth_top": top + "_reg" if comb else top, "clock": "1.0", "margin": 2,
              "wrap_note": (f", with `inputs/wrap.v` around your module (a register on every input and output, clock `clk`, top `{top}_reg`); the wrapper flops are constant and are subtracted from the area" if comb else ""),
              "session": f"rtlopt_{d}"}
    jobs.append({"run": f"rtlopt_{d}", "inputs": inputs, "params": params, "budget": 3, "maxturns": 120, "port": port}); port += 1
json.dump(jobs, open("/home/user/research/agent/jobs_rtlopt.json", "w"), indent=1); print(len(jobs))
