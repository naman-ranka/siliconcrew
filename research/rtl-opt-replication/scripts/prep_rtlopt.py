import os, re, glob, json, shutil
B = "/tmp/ext/RTL-OPT/benchmark"; D = "/home/user/research/designs/rtlopt"
RESET = {"fsm": ("rst_n", 0), "fsm_encode": ("rst_n", 0), "gray": ("rst_n", 0), "mac": ("reset", 1), "register": ("reset", 1), "ticket_machine": ("clear", 1)}
spec, eq = [], []
for d in sorted(x for x in os.listdir(B) if not x.endswith("_ref")):
    sub = glob.glob(f"{B}/{d}/*.*v")[0]; ref = glob.glob(f"{B}/{d}_ref/*.*v")[0]
    top = re.search(r"^\s*module\s+(\w+)", open(sub).read(), re.M).group(1)
    rtop = re.search(r"^\s*module\s+(\w+)", open(ref).read(), re.M).group(1)
    seq = bool(re.search(r"posedge", open(sub).read()))
    ext = os.path.splitext(sub)[1]
    for v, src, t in (("sub", sub, top), ("ref", ref, rtop)):
        os.makedirs(f"{D}/{d}/{v}", exist_ok=True)
        txt = open(src).read()
        if v == "ref": txt = re.sub(r"\bmodule\s+" + rtop + r"\b", "module " + top, txt, count=1)
        open(f"{D}/{d}/{v}/design{ext}", "w").write(txt)
        spec.append({"name": f"rtlopt/{d}/{v}", "dir": f"{D}/{d}/{v}", "top": top, "comb": not seq, "margin": 2})
    eq.append({"name": d, "top": top, "seq": seq, "reset": RESET.get(d)})
json.dump(spec, open(f"{D}/spec.json", "w"), indent=1); json.dump(eq, open(f"{D}/registry.json", "w"), indent=1)
print(len(spec), sum(e["seq"] for e in eq))
