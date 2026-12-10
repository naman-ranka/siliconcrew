import { describe, it, expect } from "vitest";
import { migrateWorkbenchUi } from "@/lib/workbenchUiStore";

describe("workbench UI persist migration v1 → v2 (#7 stale tab keys)", () => {
  it("remaps a stale code:*.vcd tab key to wavefile: (openTabs + activeTab)", () => {
    const v1 = {
      perSession: {
        s1: {
          openTabs: ["code:rtl/counter.v", "code:sim_runs/sim_0001/dump.vcd"],
          activeTab: "code:sim_runs/sim_0001/dump.vcd",
        },
      },
      lastSessionId: "s1",
    };
    const out = migrateWorkbenchUi(v1, 1) as typeof v1;
    expect(out.perSession.s1.openTabs).toEqual([
      "code:rtl/counter.v",
      "wavefile:sim_runs/sim_0001/dump.vcd",
    ]);
    expect(out.perSession.s1.activeTab).toBe("wavefile:sim_runs/sim_0001/dump.vcd");
    // untouched top-level fields survive
    expect(out.lastSessionId).toBe("s1");
  });

  it("dedups when the remapped wavefile: key is already open (no double tab)", () => {
    const v1 = {
      perSession: {
        s1: {
          openTabs: ["wavefile:a/x.vcd", "code:a/x.vcd"],
          activeTab: "code:a/x.vcd",
        },
      },
    };
    const out = migrateWorkbenchUi(v1, 1) as typeof v1;
    expect(out.perSession.s1.openTabs).toEqual(["wavefile:a/x.vcd"]);
  });

  it("leaves non-.vcd code keys alone; v3+ state is a no-op passthrough", () => {
    const state = { perSession: { s1: { openTabs: ["code:rtl/top.v"], activeTab: "code:rtl/top.v" } } };
    const out = migrateWorkbenchUi(state, 1) as typeof state;
    expect(out.perSession.s1.openTabs).toEqual(["code:rtl/top.v"]);
    expect(out.perSession.s1.activeTab).toBe("code:rtl/top.v");
    expect(migrateWorkbenchUi(state, 3)).toBe(state);
  });

  it("never throws on malformed persisted state", () => {
    expect(migrateWorkbenchUi(null, 1)).toBeNull();
    expect(migrateWorkbenchUi({ perSession: { s1: null } } as any, 1)).toEqual({ perSession: { s1: null } });
    expect(migrateWorkbenchUi({ perSession: { s1: { openTabs: "nope" } } } as any, 1)).toEqual({
      perSession: { s1: { openTabs: "nope", activeTab: null, chatOpen: false } },
    });
    expect(migrateWorkbenchUi({ perSession: "nope" } as any, 2)).toEqual({ perSession: "nope" });
  });
});

describe("workbench UI persist migration v2 → v3 (one layout)", () => {
  const v2 = {
    perSession: {
      s1: {
        openTabs: ["code:rtl/top.v", "report", "report:synth_0002"],
        activeTab: "report",
        unreadRunIds: ["sim_0003"],
        expandedDirs: ["rtl"],
        dockTab: "runs",
        dockCollapsed: true,
        chatOpen: true,
        artifactsOpen: true,
        artifactsWide: true,
        shell: "agent",
      },
      s2: { openTabs: [], activeTab: null, chatOpen: false, shell: "ide" },
    },
    lastSessionId: "s1",
  };

  it("drops posture fields + dockTab, strips the report tab, closes every agent panel", () => {
    const out = migrateWorkbenchUi(v2, 2) as { perSession: Record<string, Record<string, unknown>>; lastSessionId: string };
    expect(out.perSession.s1).toEqual({
      // `report` is the Results home tab now; per-run reports stay tabs.
      openTabs: ["code:rtl/top.v", "report:synth_0002"],
      activeTab: null,
      unreadRunIds: ["sim_0003"],
      expandedDirs: ["rtl"],
      dockCollapsed: true,
      chatOpen: false,
    });
    expect(out.perSession.s2).toEqual({ openTabs: [], activeTab: null, chatOpen: false });
    expect(out.lastSessionId).toBe("s1");
  });

  it("chains after v1 → v2 (a v1 store gets both migrations)", () => {
    const v1 = { perSession: { s1: { openTabs: ["code:x.vcd", "report"], activeTab: "code:x.vcd", chatOpen: true, shell: "agent" } } };
    const out = migrateWorkbenchUi(v1, 1) as { perSession: Record<string, Record<string, unknown>> };
    expect(out.perSession.s1).toEqual({ openTabs: ["wavefile:x.vcd"], activeTab: "wavefile:x.vcd", chatOpen: false });
  });

  it("does not remap .vcd keys again for a v2 store (v1 → v2 already ran)", () => {
    const out = migrateWorkbenchUi({ perSession: { s1: { openTabs: ["code:x.vcd"], activeTab: null } } }, 2) as {
      perSession: Record<string, Record<string, unknown>>;
    };
    expect(out.perSession.s1.openTabs).toEqual(["code:x.vcd"]);
  });
});
