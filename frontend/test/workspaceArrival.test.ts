import { describe, it, expect, beforeEach, vi } from "vitest";

import { useStore } from "@/lib/store";
import { useWorkbenchUiStore } from "@/lib/workbenchUiStore";
import { arriveAtWorkspace, openReportOnArrival } from "@/lib/workspaceArrival";
import { clearPendingFirstPrompt, setPendingFirstPrompt } from "@/lib/firstPrompt";

// Phase 2 item C + the A.1 hand-off: what happens once when a workspace has
// loaded. The IDE opens on the design report when nothing is open and the
// workspace has runs — decided once per arrival, never fighting the user —
// and a prompt parked by the launcher is sent once, to its own workspace.

const RUN = { id: "synth_0001", kind: "synth", status: "done" } as never;
const sendMessage = vi.fn();

function onSession(id: string, runs: unknown[]) {
  useStore.setState({
    currentSession: { id, name: id } as never,
    runs: runs as never,
    sendMessage,
  });
}
const tabs = (sid: string) => useWorkbenchUiStore.getState().perSession[sid]?.openTabs ?? [];

beforeEach(() => {
  localStorage.clear();
  sendMessage.mockReset();
  clearPendingFirstPrompt();
  useWorkbenchUiStore.setState({ perSession: {}, flashKey: null });
});

describe("design report on arrival (IDE)", () => {
  it("opens the design report when no tab is open and the workspace has runs", () => {
    onSession("a", [RUN]);
    const arrived = { current: null as string | null };
    arriveAtWorkspace("a", "ide", arrived);
    expect(tabs("a")).toEqual(["report"]);
    expect(useWorkbenchUiStore.getState().perSession.a.activeTab).toBe("report");
  });

  it("keeps today's empty state when the workspace has no runs", () => {
    onSession("a", []);
    arriveAtWorkspace("a", "ide", { current: null });
    expect(tabs("a")).toEqual([]);
  });

  it("never replaces a restored tab (persisted UI state wins)", () => {
    useWorkbenchUiStore.getState().openTab("a", "code:fifo.v");
    onSession("a", [RUN]);
    arriveAtWorkspace("a", "ide", { current: null });
    expect(tabs("a")).toEqual(["code:fifo.v"]);
    expect(useWorkbenchUiStore.getState().perSession.a.activeTab).toBe("code:fifo.v");
  });

  it("does nothing in the Agent view (its panel has its own Index home)", () => {
    onSession("a", [RUN]);
    arriveAtWorkspace("a", "agent", { current: null });
    expect(tabs("a")).toEqual([]);
  });

  it("fires once per arrival: a runs refresh does not reopen a report the user closed", () => {
    onSession("a", [RUN]);
    const arrived = { current: null as string | null };
    arriveAtWorkspace("a", "ide", arrived);
    useWorkbenchUiStore.getState().closeTab("a", "report");
    // Same visit: a thread-only URL change / refresh re-runs the load effect.
    onSession("a", [RUN, { id: "sim_0002", kind: "sim", status: "done" }]);
    arriveAtWorkspace("a", "ide", arrived);
    expect(tabs("a")).toEqual([]);
  });

  it("re-decides on a session switch, per session (A → B → A)", () => {
    const arrived = { current: null as string | null };
    onSession("a", [RUN]);
    arriveAtWorkspace("a", "ide", arrived);
    useWorkbenchUiStore.getState().closeTab("a", "report");

    onSession("b", []); // B has no runs: stays empty
    arriveAtWorkspace("b", "ide", arrived);
    expect(tabs("b")).toEqual([]);

    // Back to A is a new arrival: nothing is open there, so the report opens.
    onSession("a", [RUN]);
    arriveAtWorkspace("a", "ide", arrived);
    expect(tabs("a")).toEqual(["report"]);
  });

  it("does not decide (or mark arrived) for a session that is not the loaded one", () => {
    onSession("b", [RUN]);
    const arrived = { current: null as string | null };
    arriveAtWorkspace("a", "ide", arrived);
    expect(arrived.current).toBeNull();
    expect(tabs("a")).toEqual([]);
    expect(openReportOnArrival("a")).toBe(false);
  });
});

describe("launcher first prompt hand-off", () => {
  it("sends the parked prompt once, as the new workspace's first message", () => {
    setPendingFirstPrompt("fifo", "An 8-deep FIFO");
    onSession("fifo", []);
    const arrived = { current: null as string | null };
    arriveAtWorkspace("fifo", "agent", arrived);
    expect(sendMessage).toHaveBeenCalledTimes(1);
    expect(sendMessage).toHaveBeenCalledWith("An 8-deep FIFO");
    // A later re-run of the load effect (or another mount) sends nothing.
    arriveAtWorkspace("fifo", "agent", arrived);
    arriveAtWorkspace("fifo", "agent", { current: null });
    expect(sendMessage).toHaveBeenCalledTimes(1);
  });

  it("never sends a prompt parked for another workspace", () => {
    setPendingFirstPrompt("fifo", "An 8-deep FIFO");
    onSession("other", []);
    arriveAtWorkspace("other", "agent", { current: null });
    expect(sendMessage).not.toHaveBeenCalled();
  });
});
