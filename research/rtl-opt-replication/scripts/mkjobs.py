"""Make scdrive jobs for (design_dir, top, kind) entries. usage: mkjobs.py SPEC.json CLOCK_NS TAGSUFFIX [overrides_json] > jobs.json
SPEC: [{"name":..., "dir":..., "top":..., "comb": bool}]"""
import json, os, subprocess, sys, glob
spec = json.load(open(sys.argv[1])); clk = float(sys.argv[2]); suf = sys.argv[3]
ov = json.loads(sys.argv[4]) if len(sys.argv) > 4 else {}
jobs = []
for s in spec:
    files = {os.path.basename(f): f for f in sorted(glob.glob(s["dir"] + "/design.*")) + sorted(glob.glob(s["dir"] + "/*.v")) if not f.endswith("wrap.v")}
    top = s["top"]
    if s["comb"]:
        src = list(files.values())[0]
        w = subprocess.run(["python3", "/home/user/research/scripts/regwrap.py", src, top], capture_output=True, text=True)
        if w.returncode: print("WRAPFAIL", s["name"], w.stderr[-500:], file=sys.stderr); continue
        open(s["dir"] + "/wrap.v", "w").write(w.stdout); files["wrap.v"] = s["dir"] + "/wrap.v"; top = top + "_reg"
    jobs.append({"session": s["name"].replace("/", "_") + "_" + suf, "files": files, "top": top, "clock_ns": clk,
                 "tag": f"{s['name']}@{suf}", "overrides": ov, "util": s.get("util", 40), "margin": s.get("margin", 2.0)})
print(json.dumps(jobs, indent=1))
