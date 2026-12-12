"""Post-PnR metrics from a Silicon Crew ORFS run dir (6_report.json + synth_stat)."""
import glob, json, os, re, sys
def metrics(run_dir):
    rep = glob.glob(os.path.join(run_dir, "orfs_logs/*/*/base/6_report.json"))
    if not rep: return {"error": "no 6_report.json"}
    d = json.load(open(rep[0])); g = lambda k: d.get(k, 0.0) or 0.0
    total = g("finish__design__instance__area")
    tap = g("finish__design__instance__area__class:tap_cell")
    seq = g("finish__design__instance__area__class:sequential_cell")
    clk = g("finish__design__instance__area__class:clock_buffer") + g("finish__design__instance__area__class:clock_inverter")
    meta = json.load(open(os.path.join(run_dir, "run_meta.json")))
    per = meta.get("effective_clock_period_ns")
    fmax = g("finish__timing__fmax")
    ws = g("finish__timing__setup__ws"); tns = g("finish__timing__setup__tns")
    unit = 1e-3 if meta.get("sdc_time_unit") == "ps" else 1.0
    st = glob.glob(os.path.join(run_dir, "orfs_reports/*/*/base/synth_stat.txt"))
    synth_area = None
    if st:
        m = re.search(r"Chip area for (?:top )?module '[^']*': ([\d.]+)", open(st[0]).read())
        synth_area = float(m.group(1)) if m else None
    return {"run_dir": run_dir, "status": meta.get("status"), "clock_ns": per,
            "area_total_um2": round(total - 0, 3), "area_logic_um2": round(total - tap - seq - clk, 3),
            "area_seq_um2": round(seq, 3), "area_nontap_um2": round(total - tap - clk, 3), "synth_area_um2": synth_area,
            "wns_ns": round(min(ws, 0) * unit, 4), "tns_ns": round(min(tns, 0) * unit, 4),
            "worst_slack_ns": round(ws * unit, 4), "fmax_mhz": round(fmax / 1e6, 1) if fmax else None,
            "min_period_ns": round(1e3 / (fmax / 1e6), 4) if fmax else None,
            "cells": int(g("finish__design__instance__count") - g("finish__design__instance__count__class:fill_cell") - g("finish__design__instance__count__class:tap_cell")),
            "power_mw": round(g("finish__power__total") * 1e3, 4)}
if __name__ == "__main__":
    for r in sys.argv[1:]: print(json.dumps(metrics(r)))
