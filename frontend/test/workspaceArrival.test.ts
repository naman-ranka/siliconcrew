import { describe, it, expect, beforeEach, vi } from "vitest";

import { useStore } from "@/lib/store";
import { useWorkbenchUiStore } from "@/lib/workbenchUiStore";
import { arriveAtWorkspace } from "@/lib/workspaceArrival";
import { clearPendingFirstPrompt, setPendingFirstPrompt } from "@/lib/firstPrompt";

// Phase 2 A.1 hand-off: a prompt parked by the launcher is sent once, to its
// own workspace, when that workspace has loaded.

const sendMessage = vi.fn();

function onSession(id: string, runs: unknown[]) {
  useStore.setState({
    currentSession: { id, name: id } as never,
    runs: runs as never,
    sendMessage,
  });
}

beforeEach(() => {
  localStorage.clear();
  sendMessage.mockReset();
  clearPendingFirstPrompt();
  useWorkbenchUiStore.setState({ perSession: {}, flashKey: null });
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
