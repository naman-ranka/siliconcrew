"""Plant five spec-violating bugs, one at a time, and confirm the testbench fails each.

Runs against a live SiliconCrew MCP server (see sc_call.py), in its own session.
"""
import json, os, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "..", "..", "examples", "uart_core", "workspace")
P = [sys.executable, os.path.join(HERE, "sc_call.py")]
def call(tool, args):
    return subprocess.run(P + [tool, json.dumps(args)], capture_output=True, text=True).stdout
MUTANTS = [
  ("M1 tx_ready only when idle (no zero-gap TX)", "uart_tx.v",
   "assign tx_ready = !busy || frame_end;", "assign tx_ready = !busy;"),
  ("M2 RX assembles bits MSB-first", "uart_rx.v",
   "shreg <= {rx_s2, shreg[7:1]};", "shreg <= {shreg[6:0], rx_s2};"),
  ("M3 RX skips start-bit glitch re-check", "uart_rx.v",
   "if (!rx_s2) begin\n                            state   <= S_DATA;",
   "if (1'b1) begin\n                            state   <= S_DATA;"),
  ("M4 overrun flag never raised", "uart_rx.v",
   "overrun  <= rx_valid && !rx_ready;", "overrun  <= 1'b0;"),
  ("M5 RX samples at bit end, not midpoint", "uart_rx.v",
   "localparam START_WAIT = CLKS_PER_BIT / 2 - 1;", "localparam START_WAIT = CLKS_PER_BIT - 2;"),
]
import time
created = call("create_session_tool", {"session_name": "uart_mutation_check_%d" % time.time()})
print(created)
if "Created session" not in created:
    sys.exit("could not create a fresh session; refusing to write into the active one")
for f in ["uart_tx.v", "uart_rx.v", "uart_core.v", "uart_core_tb.v"]:
    call("write_file", {"filename": f, "content": open(os.path.join(SRC, f)).read()})
call("update_manifest", {"updates_json": json.dumps({"synthTop": "uart_core", "simTop": "uart_core_tb", "passMarker": "TEST PASSED"})})
rows = []
for name, f, a, b in MUTANTS:
    src = open(os.path.join(SRC, f)).read(); assert a in src, name
    call("write_file", {"filename": f, "content": src.replace(a, b)})
    r = json.loads(call("run_simulation", {}))
    tail = r.get("stdoutTail", "")
    errs = [l for l in tail.splitlines() if "ERROR" in l or "FAILED" in l]
    rows.append({"mutant": name, "sim_run": r["id"], "verdict": r["simStatus"],
                 "sample_errors_from_log_tail": errs[:2]})
    call("write_file", {"filename": f, "content": src})
r = json.loads(call("run_simulation", {}))
rows.append({"mutant": "baseline (no mutation)", "sim_run": r["id"], "verdict": r["simStatus"],
             "sample_errors_from_log_tail": []})
json.dump(rows, open("mutation_results.json", "w"), indent=2)
for row in rows:
    print(row["verdict"].ljust(12), row["mutant"])
# A regression check, not a printout: every mutant must fail and the baseline must pass.
escaped = [r["mutant"] for r in rows[:-1] if r["verdict"] == "test_passed"]
if escaped or rows[-1]["verdict"] != "test_passed":
    sys.exit("mutation check FAILED: escaped=%s baseline=%s" % (escaped, rows[-1]["verdict"]))
print("mutation check passed: %d/%d mutants caught, baseline passes" % (len(rows) - 1, len(rows) - 1))
