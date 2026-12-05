import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";

// Phase 2 review fixes: the composer cannot start two workspaces from one
// prompt, and a new workspace never inherits the previous one's live turn.
vi.mock("@/lib/api", () => ({
  projectsApi: { list: vi.fn().mockResolvedValue([]) },
  sessionsApi: {
    list: vi.fn().mockResolvedValue([]),
    get: vi.fn(),
    create: vi.fn(async (name: string) => ({ id: name, name, model_name: "m", project_id: null })),
  },
  threadsApi: { list: vi.fn().mockResolvedValue([]) },
  chatApi: { getHistory: vi.fn().mockResolvedValue([]), getThreadHistory: vi.fn().mockResolvedValue([]), createConnection: vi.fn() },
  modelsApi: { list: vi.fn().mockResolvedValue({ models: [] }) },
  workspaceApi: {},
  workbenchApi: { getWorkbench: vi.fn() },
}));

import { PromptComposer } from "@/components/launcher/PromptComposer";
import { useStore } from "@/lib/store";

describe("PromptComposer busy state", () => {
  it("stays busy after a routed start, so a second Enter starts nothing", async () => {
    const onStart = vi.fn().mockResolvedValue("routed");
    render(<PromptComposer onStart={onStart} />);
    const box = screen.getByRole("textbox");
    fireEvent.change(box, { target: { value: "a FIFO" } });
    fireEvent.keyDown(box, { key: "Enter" });
    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(1));
    await new Promise((r) => setTimeout(r, 0));
    fireEvent.keyDown(box, { key: "Enter" });
    fireEvent.click(screen.getByTestId("prompt-start"));
    await new Promise((r) => setTimeout(r, 0));
    expect(onStart).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("prompt-start")).toBeDisabled();
  });

  it("frees the composer after a non-routed hand-off (dismissed sign-in) or an error", async () => {
    const onStart = vi.fn().mockResolvedValueOnce(undefined).mockRejectedValueOnce(new Error("quota"));
    render(<PromptComposer onStart={onStart} />);
    const box = screen.getByRole("textbox");
    fireEvent.change(box, { target: { value: "a FIFO" } });
    fireEvent.click(screen.getByTestId("prompt-start"));
    await waitFor(() => expect(screen.getByTestId("prompt-start")).not.toBeDisabled());
    fireEvent.click(screen.getByTestId("prompt-start"));
    await screen.findByRole("alert");
    expect(screen.getByTestId("prompt-start")).not.toBeDisabled();
    expect(onStart).toHaveBeenCalledTimes(2);
  });
});

describe("createSession clears the previous workspace's live turn", () => {
  beforeEach(() => {
    useStore.setState({ sessions: [], currentSession: null, ws: null } as any);
  });
  it("isStreaming / partial reply do not carry over (else the first prompt would queue forever)", async () => {
    useStore.setState({
      isStreaming: true,
      streamingMessage: { role: "assistant", content: "half a reply" },
      activeTurnId: "turn-B",
    } as any);
    await useStore.getState().createSession("fifo", "m", null);
    const s = useStore.getState() as any;
    expect(s.isStreaming).toBe(false);
    expect(s.activeTurnId ?? null).toBeNull();
    expect(s.streamingMessage ?? null).toBeNull();
  });
});
