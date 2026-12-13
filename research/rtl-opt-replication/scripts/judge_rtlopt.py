import os, shutil, subprocess, sys, glob
for d in sys.argv[1:]:
    f = f"/home/user/agentruns/rtlopt_{d}/sc_ws/rtlopt_{d}/final.v"
    if not os.path.exists(f): print(d, "no final.v"); continue
    os.makedirs(f"designs/rtlopt/{d}/sc_agent", exist_ok=True); shutil.copy(f, f"designs/rtlopt/{d}/sc_agent/design.v")
    subprocess.run(["python3", "scripts/eq_rtlopt.py", "sc_agent", d])
