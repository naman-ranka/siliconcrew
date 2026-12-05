import type { DesignReport, RunReport } from "@/types";

// Real payloads captured from the backend (src/reports) on a fixture
// workspace: GET /report and GET /runs/{id}/report. Tests clone before mutating.

export const DESIGN_REPORT: DesignReport = {
  "schema_version": 1,
  "design": {
    "top": "counter",
    "platform": "sky130hd",
    "file_count": 1,
    "files_changed_at": "2026-12-05T00:54:53.176220+00:00"
  },
  "checks": [
    {
      "id": "lint",
      "label": "Lint",
      "subject": null,
      "verdict": "pass",
      "detail": "0 errors \u00b7 0 warnings \u00b7 verilator",
      "source": "verilator",
      "run_id": "lint-d52bf43d",
      "kind": "lint",
      "finished_at": "2026-12-05T00:54:53.371768+00:00",
      "freshness": "current",
      "freshness_reason": "",
      "newer": []
    },
    {
      "id": "sim.rtl",
      "label": "RTL sim",
      "subject": "counter_tb",
      "verdict": "pass",
      "detail": "printed \"TEST PASSED\"",
      "source": null,
      "run_id": "sim_0001",
      "kind": "sim",
      "finished_at": "2026-12-05T00:54:53.386769+00:00",
      "freshness": "current",
      "freshness_reason": "",
      "newer": []
    },
    {
      "id": "timing",
      "label": "Timing",
      "subject": null,
      "verdict": "none",
      "detail": "the reports carry no worst-slack line, and ORFS clamps a positive WNS to 0, so the margin cannot be judged",
      "source": "6_finish.rpt",
      "run_id": "synth_0002",
      "kind": "synth",
      "finished_at": "2026-12-03T05:27:16.365741+00:00",
      "freshness": "unverified",
      "freshness_reason": "this run did not record its input files",
      "newer": []
    },
    {
      "id": "signoff",
      "label": "Signoff",
      "subject": null,
      "verdict": "pass",
      "detail": "final artifacts present, route DRC clean",
      "source": null,
      "run_id": "synth_0002",
      "kind": "synth",
      "finished_at": "2026-12-03T05:27:16.365741+00:00",
      "freshness": "unverified",
      "freshness_reason": "this run did not record its input files",
      "newer": []
    },
    {
      "id": "constraints",
      "label": "Constraints",
      "subject": null,
      "verdict": "pass",
      "detail": "clock from requested",
      "source": null,
      "run_id": "synth_0002",
      "kind": "synth",
      "finished_at": "2026-12-03T05:27:16.365741+00:00",
      "freshness": "unverified",
      "freshness_reason": "this run did not record its input files",
      "newer": []
    },
    {
      "id": "equiv",
      "label": "Equivalence",
      "subject": null,
      "verdict": "none",
      "detail": "this flow does not run an equivalence check",
      "source": null,
      "run_id": "synth_0002",
      "kind": "synth",
      "finished_at": "2026-12-03T05:27:16.365741+00:00",
      "freshness": "unverified",
      "freshness_reason": "this run did not record its input files",
      "newer": []
    }
  ],
  "not_run": [
    {
      "id": "sim.gate",
      "label": "Gate sim"
    }
  ],
  "in_flight": [],
  "spec": [],
  "metrics": {
    "run_id": "synth_0002",
    "baseline_run_id": null,
    "freshness": "unverified",
    "freshness_reason": "this run did not record its input files",
    "items": [
      {
        "id": "wns",
        "label": "WNS",
        "value": 0.05,
        "unit": "ns",
        "better": "higher",
        "qualifier": "clamped by ORFS: positive slack reads 0",
        "source": "6_finish.rpt"
      }
    ]
  },
  "records": [
    {
      "id": "sim_0001",
      "kind": "sim",
      "tool": "simulation_tool",
      "plugin": null,
      "status": "passed",
      "finished_at": "2026-12-05T00:54:53.386769+00:00",
      "note": null
    },
    {
      "id": "lint-d52bf43d",
      "kind": "lint",
      "tool": "linter_tool",
      "plugin": null,
      "status": "passed",
      "finished_at": "2026-12-05T00:54:53.371768+00:00",
      "note": null
    },
    {
      "id": "synth_0002",
      "kind": "synth",
      "tool": "retry_pd",
      "plugin": null,
      "status": "passed",
      "finished_at": "2026-12-03T05:27:16.365741+00:00",
      "note": null
    }
  ],
  "record_count": 3
};

export const RUN_LINT: RunReport = {
  "result": {
    "schema_version": 1,
    "id": "lint-d52bf43d",
    "kind": "lint",
    "tool": "linter_tool",
    "plugin": null,
    "status": "passed",
    "started_at": "2026-12-05T00:54:53.371768+00:00",
    "finished_at": "2026-12-05T00:54:53.371768+00:00",
    "elapsed_sec": null,
    "parent_id": null,
    "note": null,
    "inputs": {
      "top": null,
      "files": [
        {
          "path": "counter.v",
          "role": "rtl",
          "sha256": "b632354b706161e9039e56c7e6f4318e4b7fc6447d0fa2d01ad5090642a5d73f"
        }
      ],
      "params": {
        "engine": "verilator"
      }
    },
    "steps": [],
    "checks": [
      {
        "id": "lint",
        "label": "Lint",
        "subject": null,
        "scope": "design",
        "verdict": "pass",
        "detail": "0 errors \u00b7 0 warnings \u00b7 verilator",
        "source": "verilator"
      }
    ],
    "metrics": [],
    "findings": {
      "total": 0,
      "items": []
    },
    "artifacts": [],
    "output_tail": "verilator --lint-only --timing -Wall -Wno-fatal -Wno-EOFNEWLINE -Wno-DECLFILENAME --relative-includes -MMD --Mdir /tmp/lint_deps_y66cmxae /tmp/ws1/counter.v"
  },
  "freshness": "current",
  "freshness_reason": "",
  "baseline_run_id": null
};

export const RUN_SIM: RunReport = {
  "result": {
    "schema_version": 1,
    "id": "sim_0001",
    "kind": "sim",
    "tool": "simulation_tool",
    "plugin": null,
    "status": "passed",
    "started_at": "2026-12-05T00:54:53.373371+00:00",
    "finished_at": "2026-12-05T00:54:53.386769+00:00",
    "elapsed_sec": 0.013,
    "parent_id": null,
    "note": null,
    "inputs": {
      "top": "counter_tb",
      "files": [
        {
          "path": "counter.v",
          "role": "rtl",
          "sha256": "b632354b706161e9039e56c7e6f4318e4b7fc6447d0fa2d01ad5090642a5d73f"
        },
        {
          "path": "counter_tb.v",
          "role": "tb",
          "sha256": "5eae46a9119c139fd776400ee35c362a5b1f2fcd79e880176bf36a33565f38f0"
        }
      ],
      "params": {
        "mode": "rtl"
      }
    },
    "steps": [],
    "checks": [
      {
        "id": "sim.rtl",
        "label": "RTL sim",
        "subject": "counter_tb",
        "scope": "design",
        "verdict": "pass",
        "detail": "printed \"TEST PASSED\"",
        "source": null
      }
    ],
    "metrics": [],
    "findings": {
      "total": 0,
      "items": []
    },
    "artifacts": [
      {
        "role": "waveform",
        "label": "w.vcd",
        "path": "sim_runs/sim_0001/w.vcd"
      },
      {
        "role": "log",
        "label": "sim.log",
        "path": "sim_runs/sim_0001/sim.log"
      }
    ],
    "output_tail": "VCD info: dumpfile w.vcd opened for output.\nVCD warning: $dumpvars: Package ($unit) is not dumpable with VCD.\nTEST PASSED\n/tmp/ws1/counter_tb.v:4: $finish called at 112000 (1ps)"
  },
  "freshness": "current",
  "freshness_reason": "",
  "baseline_run_id": null
};

export const RUN_SYNTH: RunReport = {
  "result": {
    "schema_version": 1,
    "id": "synth_0002",
    "kind": "synth",
    "tool": "retry_pd",
    "plugin": null,
    "status": "passed",
    "started_at": "2026-12-03T05:27:16.362515+00:00",
    "finished_at": "2026-12-03T05:27:16.365741+00:00",
    "elapsed_sec": 0.0,
    "parent_id": "synth_0001",
    "note": null,
    "inputs": {
      "top": "demo_top",
      "files": null,
      "params": {
        "platform": "sky130hd",
        "clock_period_ns": 10.0,
        "utilization": 5,
        "retry_from": "cts"
      }
    },
    "steps": [
      {
        "id": "constraints",
        "label": "constraints",
        "status": "passed",
        "elapsed_sec": null
      },
      {
        "id": "synth",
        "label": "synth",
        "status": "passed",
        "elapsed_sec": null
      },
      {
        "id": "floorplan",
        "label": "floorplan",
        "status": "passed",
        "elapsed_sec": null
      },
      {
        "id": "place",
        "label": "place",
        "status": "passed",
        "elapsed_sec": null
      },
      {
        "id": "cts",
        "label": "cts",
        "status": "passed",
        "elapsed_sec": null
      },
      {
        "id": "grt",
        "label": "grt",
        "status": "passed",
        "elapsed_sec": null
      },
      {
        "id": "route",
        "label": "route",
        "status": "passed",
        "elapsed_sec": null
      },
      {
        "id": "finish",
        "label": "finish",
        "status": "passed",
        "elapsed_sec": null
      }
    ],
    "checks": [
      {
        "id": "constraints",
        "label": "Constraints",
        "subject": null,
        "scope": "design",
        "verdict": "pass",
        "detail": "clock from requested",
        "source": null
      },
      {
        "id": "timing",
        "label": "Timing",
        "subject": null,
        "scope": "design",
        "verdict": "none",
        "detail": "the reports carry no worst-slack line, and ORFS clamps a positive WNS to 0, so the margin cannot be judged",
        "source": "6_finish.rpt"
      },
      {
        "id": "signoff",
        "label": "Signoff",
        "subject": null,
        "scope": "design",
        "verdict": "pass",
        "detail": "final artifacts present, route DRC clean",
        "source": null
      },
      {
        "id": "equiv",
        "label": "Equivalence",
        "subject": null,
        "scope": "design",
        "verdict": "none",
        "detail": "this flow does not run an equivalence check",
        "source": null
      }
    ],
    "metrics": [
      {
        "id": "wns",
        "label": "WNS",
        "value": 0.05,
        "unit": "ns",
        "better": "higher",
        "qualifier": "clamped by ORFS: positive slack reads 0",
        "source": "6_finish.rpt"
      }
    ],
    "findings": {
      "total": 0,
      "items": []
    },
    "artifacts": [
      {
        "role": "netlist",
        "label": "6_final.v",
        "path": "synth_runs/synth_0002/orfs_results/sky130hd/demo_top/base/6_final.v"
      },
      {
        "role": "report",
        "label": "6_finish.rpt",
        "path": "synth_runs/synth_0002/orfs_reports/sky130hd/demo_top/base/6_finish.rpt"
      }
    ],
    "output_tail": null
  },
  "freshness": "unverified",
  "freshness_reason": "this run did not record its input files",
  "baseline_run_id": null
};

export const clone = <T,>(v: T): T => JSON.parse(JSON.stringify(v)) as T;
