import { describe, it, expect, beforeEach, vi } from "vitest";
import { act, render } from "@testing-library/react";

// The agent panel is keep-alive (mounted while closed, so a draft survives
// ⌘I). ChatArea's Codex pre-warm must still fire only when the panel is OPEN:
// a closed panel never spawns a worker nobody asked for.

vi.mock("@/lib/api", () => ({
  projectsApi: { list: vi.fn().mockResolvedValue([]) },
  sessionsApi: { list: vi.fn().mockResolvedValue([]) },
  threadsApi: {},
  modelsApi: { list: vi.fn().mockResolvedValue({ models: [], default: "x" }) },
  chatApi: {},
  workspaceApi: {},
  workbenchApi: {},
  keysApi: { list: vi.fn(), save: vi.fn(), remove: vi.fn() },
}));
vi.mock("@/components/chat/MessageList", () => ({ MessageList: () => null }));
vi.mock("@/components/chat/ChatInput", () => ({ ChatInput: () => null }));
vi.mock("@/components/chat/ThreadSwitcher", () => ({ ThreadSwitcher: () => null }));

import { ChatArea } from "@/components/chat/ChatArea";
import { useStore } from "@/lib/store";
import { useWorkbenchUiStore } from "@/lib/workbenchUiStore";

const prewarm = vi.fn(async () => {});

beforeEach(() => {
  vi.useFakeTimers();
  prewarm.mockClear();
  useWorkbenchUiStore.setState({ perSession: {} });
  useStore.setState({
    currentSession: { id: "s1", name: "s1" },
    activeThreadId: "t1",
    agentRuntime: "codex",
    chatError: null,
    chatErrorCode: null,
    prewarmAgentRuntime: prewarm,
  } as never);
});

describe("ChatArea pre-warm follows the panel being open", () => {
  it("does not pre-warm while the panel is closed; does once it opens", () => {
    render(<ChatArea />);
    act(() => void vi.advanceTimersByTime(500));
    expect(prewarm).not.toHaveBeenCalled();
    act(() => useWorkbenchUiStore.getState().setChatOpen("s1", true));
    act(() => void vi.advanceTimersByTime(500));
    expect(prewarm).toHaveBeenCalledTimes(1);
    vi.useRealTimers();
  });
});
