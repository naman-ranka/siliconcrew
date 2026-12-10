import { describe, it, expect, beforeEach, vi } from "vitest";
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";

// bench-ui PR 2: ONE workspace layout. The agent is a right panel, closed by
// default; ⌘I and the top-bar "Agent" button toggle it; a `?chat=` link and
// a legacy `?view=agent` bookmark open it (the legacy param is then dropped
// from the URL).

const { replace, stub } = vi.hoisted(() => ({
  replace: vi.fn(),
  stub: (name: string) => () => <div data-testid={`stub-${name}`} />,
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace, push: vi.fn() }),
}));
vi.mock("@/lib/api", () => ({
  projectsApi: { list: async () => [] },
  sessionsApi: { list: async () => [] },
  threadsApi: { list: async () => [] },
  modelsApi: {},
  chatApi: {},
  workspaceApi: {},
  workbenchApi: {},
}));
vi.mock("@/lib/useWorkbenchSync", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/useWorkbenchSync")>()),
  useWorkbenchSync: () => {},
}));
vi.mock("@/lib/commands", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/commands")>()),
  runCommand: vi.fn(),
}));
vi.mock("@/lib/auth", () => ({
  useAuth: () => ({ enabled: false, status: "anonymous", user: null, signIn: vi.fn(), signOut: vi.fn() }),
}));
// Surfaces are stubbed: the layout and its wiring are under test.
vi.mock("@/components/chat/ChatArea", () => ({ ChatArea: stub("chat") }));
vi.mock("@/components/workbench/FileExplorer", () => ({ FileExplorer: stub("explorer") }));
vi.mock("@/components/workbench/RunsPane", () => ({ RunsSection: stub("runs"), RunsPane: stub("runs") }));
vi.mock("@/components/workbench/ArtifactCenter", () => ({ ArtifactCenter: stub("center") }));
vi.mock("@/components/workbench/BottomDock", () => ({ BottomDock: stub("dock") }));
vi.mock("@/components/workbench/CommandSurface", () => ({ CommandSurface: stub("surface") }));
vi.mock("@/components/workbench/Breadcrumb", () => ({ Breadcrumb: stub("crumb") }));
vi.mock("@/components/workbench/LivePill", () => ({ LivePill: stub("pill") }));
vi.mock("@/components/workbench/ProfileMenu", () => ({ ProfileMenu: stub("profile"), REPO_URL: "#" }));
vi.mock("@/components/settings/SettingsModal", () => ({ SettingsModal: stub("settings") }));

import { useStore } from "@/lib/store";
import { useWorkbenchUiStore } from "@/lib/workbenchUiStore";
import { Workbench } from "@/components/workbench/Workbench";
import { ALT_CODE_COMMANDS, COMMANDS, runCommand } from "@/lib/commands";

class RO {
  observe() {}
  unobserve() {}
  disconnect() {}
}
(globalThis as { ResizeObserver?: unknown }).ResizeObserver ??= RO;

function seed(threads: { id: string }[] = []) {
  useStore.setState({
    currentSession: null,
    sessions: [],
    projects: [],
    threads,
    activeThreadId: null,
    messages: [],
    isStreaming: false,
    workspaceError: null,
    runs: [],
    manifest: null,
    activity: { serverEvents: [], localEvents: [], status: "ready", nextBefore: null, error: null },
    loadWorkbench: async () => {},
    selectSessionById: async (id: string) => {
      useStore.setState({ currentSession: { id, name: id } as never });
      return { ok: true };
    },
    selectThread: async (id: string) => useStore.setState({ activeThreadId: id }),
    loadThreads: async () => {},
  } as never);
}

beforeEach(() => {
  localStorage.clear();
  replace.mockClear();
  useWorkbenchUiStore.setState({ perSession: {}, paletteOpen: false, quickOpenOpen: false, quickSwitchOpen: false });
});

describe("Workbench: one layout, agent panel", () => {
  it("opens with the agent panel CLOSED and the top-bar Agent button offering it", async () => {
    seed();
    render(<Workbench sessionId="s1" />);
    const agent = await screen.findByTestId("topbar-agent");
    await waitFor(() => expect(agent).not.toBeDisabled());
    expect(screen.queryByTestId("agent-panel")).toBeNull();
    expect(agent).toHaveAttribute("aria-pressed", "false");
    expect(agent).toHaveTextContent("⌘I");
    // The vertical "Assistant" rail is gone.
    expect(screen.queryByTestId("assistant-rail-open")).toBeNull();
    // Never rewrites a clean URL.
    expect(replace).not.toHaveBeenCalled();

    fireEvent.click(agent);
    expect(await screen.findByTestId("agent-panel")).toBeInTheDocument();
    expect(agent).toHaveAttribute("aria-pressed", "true");
  });

  it("⌘I toggles the panel", async () => {
    seed();
    render(<Workbench sessionId="s1" />);
    await waitFor(() => expect(useStore.getState().currentSession?.id).toBe("s1"));
    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "i", metaKey: true, bubbles: true }));
    });
    expect(await screen.findByTestId("agent-panel")).toBeInTheDocument();
    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "i", metaKey: true, bubbles: true }));
    });
    await waitFor(() => expect(screen.queryByTestId("agent-panel")).toBeNull());
  });

  it("legacy ?view=agent opens the panel once, then drops `view` from the URL", async () => {
    seed();
    render(<Workbench sessionId="s1" legacyView="agent" />);
    expect(await screen.findByTestId("agent-panel")).toBeInTheDocument();
    expect(replace).toHaveBeenCalledWith("/w/s1", { scroll: false });
    expect(useWorkbenchUiStore.getState().perSession.s1.chatOpen).toBe(true);
  });

  it("legacy ?view=ide is dropped from the URL without opening anything", async () => {
    seed();
    render(<Workbench sessionId="s1" legacyView="ide" threadId={null} />);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/w/s1", { scroll: false }));
    expect(screen.queryByTestId("agent-panel")).toBeNull();
  });

  it("a ?chat= link opens the panel on that chat", async () => {
    seed([{ id: "t1" }]);
    render(<Workbench sessionId="s1" threadId="t1" />);
    expect(await screen.findByTestId("agent-panel")).toBeInTheDocument();
    await waitFor(() => expect(useStore.getState().activeThreadId).toBe("t1"));
  });

  it("shows a live dot on the Agent button while a turn streams with the panel closed", async () => {
    seed();
    render(<Workbench sessionId="s1" />);
    await screen.findByTestId("topbar-agent");
    expect(screen.queryByTestId("topbar-agent-live")).toBeNull();
    act(() => useStore.setState({ isStreaming: true }));
    expect(screen.getByTestId("topbar-agent-live")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("topbar-agent"));
    // Open panel: the conversation itself shows the turn.
    expect(screen.queryByTestId("topbar-agent-live")).toBeNull();
  });
});

describe("Top bar: the run commands with their keys", () => {
  it("one key-string per command drives both the label and the ⌥ binding", () => {
    expect(COMMANDS.lint.keys).toBe("⌥L");
    expect(COMMANDS.sim.keys).toBe("⌥S");
    expect(COMMANDS.synth.keys).toBe("⌥Y");
    expect(ALT_CODE_COMMANDS).toEqual({ KeyL: "lint", KeyS: "sim", KeyY: "synth" });
  });

  it("shows Lint ⌥L · Simulate ⌥S · Synthesize ⌥Y · Commands ⌘K · Agent ⌘I, and runs on click", async () => {
    seed();
    render(<Workbench sessionId="s1" />);
    const lint = await screen.findByTestId("topbar-lint");
    await waitFor(() => expect(lint).not.toBeDisabled());
    expect(lint).toHaveTextContent("⌥L");
    expect(screen.getByTestId("topbar-sim")).toHaveTextContent("⌥S");
    expect(screen.getByTestId("topbar-synth")).toHaveTextContent("⌥Y");
    expect(screen.getByTestId("topbar-commands")).toHaveTextContent("⌘K");
    fireEvent.click(screen.getByTestId("topbar-sim"));
    expect(runCommand).toHaveBeenCalledWith("sim");
  });
});
