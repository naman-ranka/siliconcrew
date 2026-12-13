import json, os, shutil, glob, subprocess
R = "/tmp/ext/rtlscout"; UP = "/tmp/ext/RTLRewriter-Bench"; D = "/home/user/research/designs/rtlr"
cases = json.load(open(f"{R}/benchmarks/rtl_rewriter/rewriter_cases.json"))["cases"]
reg = []
for c in cases:
    cid = c["case_id"]; info = json.load(open(f"{R}/artifacts/rtlrewriter_benchmark_results/designs/cells_run/{cid}/verilog/INFO.json"))
    top = info["top_module"]
    srcs = {"base": f"{R}/benchmarks/rtl_rewriter/{cid}/context/starting_point.v",
            "rtlscout_v": f"{R}/artifacts/rtlrewriter_benchmark_results/designs/cells_run/{cid}/verilog/best.sv",
            "rtlscout_s": f"{R}/artifacts/rtlrewriter_benchmark_results/designs/cells_run/{cid}/spirehdl/best.v"}
    rf = c["reproduced"].get("rtlr_file")
    if rf and os.path.exists(f"{UP}/{c['directory']}/{rf}") and os.path.getsize(f"{UP}/{c['directory']}/{rf}") > 0:
        srcs["rtlrewriter"] = f"{UP}/{c['directory']}/{rf}"
    sinfo = json.load(open(f"{R}/artifacts/rtlrewriter_benchmark_results/designs/cells_run/{cid}/spirehdl/INFO.json"))
    for v, s in srcs.items():
        os.makedirs(f"{D}/{cid}/{v}", exist_ok=True)
        ext = ".sv" if s.endswith(".sv") else ".v"
        shutil.copy(s, f"{D}/{cid}/{v}/design{ext}")
    reg.append({"case": cid, "top": top, "type": info["type"], "spire_top": sinfo.get("top_module"), "variants": list(srcs),
                "cec": {"v": info.get("cec_status"), "s": sinfo.get("cec_status")}})
json.dump(reg, open(f"{D}/registry.json", "w"), indent=1)
for r in reg: print(r)
