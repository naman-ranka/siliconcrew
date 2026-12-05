import { describe, it, expect, beforeEach, vi } from "vitest";

import { useStore } from "@/lib/store";
import { useWorkbenchUiStore } from "@/lib/workbenchUiStore";
import { arriveAtWorkspace, openReportOnArrival, showIdeView } from "@/lib/workspaceArrival";
import { clearPendingFirstPrompt, setPendingFirstPrompt } from "@/lib/firstPrompt";

// Phase 2 item C + the A.1 hand-off: what happens once when a workspace has
// loaded. The IDE opens on the design report when nothing is open and the
// workspace has runs — decided once per arrival, never fighting the user —
// and a prompt parked by the launcher is sent once, to its own workspace.

const RUN = { id: "synth_0001", kind: "synth", status: "done" } as never;
const sendMessage = vi.fn();

function onSession(id: string, runs: unknown[], messages: unknown[] = []) {
  useStore.setState({
    currentSession: { id, name: id } as never,
    runs: runs as never,
    messages: messages as never,
    sendMessage,
  });
}
/** One Workbench mount's per-visit records, and its load effect's arrival
 *  step: arrive, then the IDE rule when the view is IDE. */
type Visit = { arrived: { current: string | null }; ide: { current: string | null } };
const visit = (): Visit => ({ arrived: { current: null }, ide: { current: null } });
function arrive(sid: string, view: "agent" | "ide", v: Visit = visit()) {
  if (arriveAtWorkspace(sid, v.arrived, view) && view === "ide") showIdeView(sid, v.ide);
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
    const v = visit();
    arrive("a", "ide", v);
    expect(tabs("a")).toEqual(["report"]);
    expect(useWorkbenchUiStore.getState().perSession.a.activeTab).toBe("report");
  });

  it("keeps today's empty state when the workspace has no runs", () => {
    onSession("a", []);
    arrive("a", "ide");
    expect(tabs("a")).toEqual([]);
  });

  it("never replaces a restored tab (persisted UI state wins)", () => {
    useWorkbenchUiStore.getState().openTab("a", "code:fifo.v");
    onSession("a", [RUN]);
    arrive("a", "ide");
    expect(tabs("a")).toEqual(["code:fifo.v"]);
    expect(useWorkbenchUiStore.getState().perSession.a.activeTab).toBe("code:fifo.v");
  });

  it("does nothing in the Agent view when the chat has history (its panel has its own Index home)", () => {
    onSession("a", [RUN], [{ role: "user", content: "hi" }]);
    arrive("a", "agent");
    expect(tabs("a")).toEqual([]);
  });

  it("fires once per arrival: a runs refresh does not reopen a report the user closed", () => {
    onSession("a", [RUN]);
    const v = visit();
    arrive("a", "ide", v);
    useWorkbenchUiStore.getState().closeTab("a", "report");
    // Same visit: a thread-only URL change / refresh re-runs the load effect.
    onSession("a", [RUN, { id: "sim_0002", kind: "sim", status: "done" }]);
    arrive("a", "ide", v);
    expect(tabs("a")).toEqual([]);
  });

  it("re-decides on a session switch, per session (A → B → A)", () => {
    const v = visit();
    onSession("a", [RUN]);
    arrive("a", "ide", v);
    useWorkbenchUiStore.getState().closeTab("a", "report");

    onSession("b", []); // B has no runs: stays empty
    arrive("b", "ide", v);
    expect(tabs("b")).toEqual([]);

    // Back to A is a new arrival: nothing is open there, so the report opens.
    onSession("a", [RUN]);
    arrive("a", "ide", v);
    expect(tabs("a")).toEqual(["report"]);
  });

  it("does not decide (or mark arrived) for a session that is not the loaded one", () => {
    onSession("b", [RUN]);
    const v = visit();
    arrive("a", "ide", v);
    expect(v.arrived.current).toBeNull();
    expect(tabs("a")).toEqual([]);
    expect(openReportOnArrival("a")).toBe(false);
  });
});

describe("design report on the first switch to the IDE (Agent arrival)", () => {
  it("opens the report the first time the IDE view shows in this visit", () => {
    onSession("a", [RUN], [{ role: "user", content: "hi" }]);
    const v = visit();
    arrive("a", "agent", v);
    expect(tabs("a")).toEqual([]);
    showIdeView("a", v.ide); // the user toggles to IDE
    expect(tabs("a")).toEqual(["report"]);
    expect(useWorkbenchUiStore.getState().perSession.a.activeTab).toBe("report");
  });

  it("decides once per (session, IDE) per visit: IDE → Agent → IDE keeps a closed report closed", () => {
    onSession("a", [RUN]);
    const v = visit();
    arrive("a", "agent", v);
    showIdeView("a", v.ide);
    useWorkbenchUiStore.getState().closeTab("a", "report");
    showIdeView("a", v.ide); // toggled away and back
    expect(tabs("a")).toEqual([]);
  });

  it("an IDE arrival already decided: a later toggle back to IDE does not re-decide", () => {
    onSession("a", [RUN]);
    const v = visit();
    arrive("a", "ide", v);
    useWorkbenchUiStore.getState().closeTab("a", "report");
    showIdeView("a", v.ide);
    expect(tabs("a")).toEqual([]);
  });

  it("never fires for a session that is not the loaded one", () => {
    onSession("b", [RUN]);
    const v = visit();
    showIdeView("a", v.ide);
    expect(v.ide.current).toBeNull();
    expect(tabs("a")).toEqual([]);
  });
});

describe("launcher first prompt hand-off", () => {
  it("sends the parked prompt once, as the new workspace's first message", () => {
    setPendingFirstPrompt("fifo", "An 8-deep FIFO");
    onSession("fifo", []);
    const v = visit();
    arrive("fifo", "agent", v);
    expect(sendMessage).toHaveBeenCalledTimes(1);
    expect(sendMessage).toHaveBeenCalledWith("An 8-deep FIFO");
    // A later re-run of the load effect (or another mount) sends nothing.
    arrive("fifo", "agent", v);
    arrive("fifo", "agent");
    expect(sendMessage).toHaveBeenCalledTimes(1);
  });

  it("never sends a prompt parked for another workspace", () => {
    setPendingFirstPrompt("fifo", "An 8-deep FIFO");
    onSession("other", []);
    arrive("other", "agent");
    expect(sendMessage).not.toHaveBeenCalled();
  });
});

describe("Agent arrival at a workspace with results and an empty chat", () => {
  const ui = (sid: string) => useWorkbenchUiStore.getState().perSession[sid];
  it("slides the artifacts panel open on the design report (e.g. a forked example)", () => {
    onSession("uart", [RUN]);
    arrive("uart", "agent");
    expect(tabs("uart")).toEqual(["report"]);
    expect(ui("uart").artifactsOpen).toBe(true);
  });
  it("leaves a chat with history alone", () => {
    onSession("uart", [RUN], [{ role: "user", content: "hi" }]);
    arrive("uart", "agent");
    expect(tabs("uart")).toEqual([]);
    expect(ui("uart")?.artifactsOpen ?? false).toBe(false);
  });
  it("does nothing when a launcher first prompt is being sent, or there are no runs", () => {
    setPendingFirstPrompt("uart", "go");
    onSession("uart", [RUN]);
    arrive("uart", "agent");
    expect(tabs("uart")).toEqual([]);
    onSession("empty", []);
    arrive("empty", "agent");
    expect(tabs("empty")).toEqual([]);
  });
});
