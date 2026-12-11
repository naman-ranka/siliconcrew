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
// The chat stub keeps its draft in LOCAL state, exactly like ChatInput: if
// the panel unmounts, the draft is gone.
vi.mock("@/components/chat/ChatArea", async () => {
  const React = await import("react");
  return {
    ChatArea: () => {
      const [draft, setDraft] = React.useState("");
      return (
        <textarea data-testid="stub-composer" value={draft} onChange={(e) => setDraft(e.target.value)} />
      );
    },
  };
});
vi.mock("@/components/workbench/FileExplorer", () => ({ FileExplorer: stub("explorer") }));
// RunsSection stub counts its mounts: collapse/expand must not remount it
// (that resets the kind filter and closes an open Compare dialog).
const { runsMounts } = vi.hoisted(() => ({ runsMounts: { n: 0 } }));
vi.mock("@/components/workbench/RunsPane", async () => {
  const React = await import("react");
  const RunsSection = () => {
    React.useEffect(() => {
      runsMounts.n += 1;
    }, []);
    return <div data-testid="stub-runs" />;
  };
  return { RunsSection, RunsPane: RunsSection };
});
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

// Keep-alive: the agent panel is ALWAYS mounted; closed = width 0 + inert.
const expectAgentClosed = () => {
  const panel = screen.getByTestId("agent-panel");
  expect(panel).toHaveAttribute("data-state", "closed");
  expect(panel).toHaveAttribute("inert");
};
const expectAgentOpen = () => {
  const panel = screen.getByTestId("agent-panel");
  expect(panel).toHaveAttribute("data-state", "open");
  expect(panel).not.toHaveAttribute("inert");
};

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
    expectAgentClosed();
    expect(agent).toHaveAttribute("aria-pressed", "false");
    expect(agent).toHaveTextContent("⌘I");
    // The vertical "Assistant" rail is gone.
    expect(screen.queryByTestId("assistant-rail-open")).toBeNull();
    // Never rewrites a clean URL.
    expect(replace).not.toHaveBeenCalled();

    fireEvent.click(agent);
    await waitFor(() => expectAgentOpen());
    expect(agent).toHaveAttribute("aria-pressed", "true");
  });

  it("⌘I toggles the panel", async () => {
    seed();
    render(<Workbench sessionId="s1" />);
    await waitFor(() => expect(useStore.getState().currentSession?.id).toBe("s1"));
    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "i", metaKey: true, bubbles: true }));
    });
    await waitFor(() => expectAgentOpen());
    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "i", metaKey: true, bubbles: true }));
    });
    await waitFor(() => expectAgentClosed());
  });

  it("keep-alive: an unsent draft survives ⌘I from the composer, and the X", async () => {
    seed();
    render(<Workbench sessionId="s1" />);
    await waitFor(() => expect(useStore.getState().currentSession?.id).toBe("s1"));
    fireEvent.click(screen.getByTestId("topbar-agent"));
    await waitFor(() => expectAgentOpen());
    const composer = screen.getByTestId("stub-composer") as HTMLTextAreaElement;
    fireEvent.change(composer, { target: { value: "make the fifo 32 deep" } });
    composer.focus();
    // ⌘I fired from INSIDE the composer (capture phase on window).
    act(() => {
      composer.dispatchEvent(new KeyboardEvent("keydown", { key: "i", metaKey: true, bubbles: true }));
    });
    await waitFor(() => expectAgentClosed());
    // Focus left the inert panel for the Agent toggle: keys keep working.
    expect(document.activeElement).toBe(screen.getByTestId("topbar-agent"));
    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "i", metaKey: true, bubbles: true }));
    });
    await waitFor(() => expectAgentOpen());
    expect((screen.getByTestId("stub-composer") as HTMLTextAreaElement).value).toBe("make the fifo 32 deep");
    // The panel's own X closes it the same way.
    fireEvent.click(screen.getByRole("button", { name: "Close agent" }));
    await waitFor(() => expectAgentClosed());
    fireEvent.click(screen.getByTestId("topbar-agent"));
    await waitFor(() => expectAgentOpen());
    expect((screen.getByTestId("stub-composer") as HTMLTextAreaElement).value).toBe("make the fifo 32 deep");
  });

  it("closed panel: inert, hidden from AT, and its resize handle is out of the Tab order", async () => {
    seed();
    const { container } = render(<Workbench sessionId="s1" />);
    await waitFor(() => expect(useStore.getState().currentSession?.id).toBe("s1"));
    const panel = screen.getByTestId("agent-panel");
    expect(panel).toHaveAttribute("inert");
    expect(panel).toHaveAttribute("aria-hidden", "true");
    // No border while closed: it would leave a visible 1px sliver.
    expect(panel.className).not.toContain("border-l");
    // The panel is collapsed to zero width (flex-grow 0) in the layout.
    expect((panel.parentElement as HTMLElement).style.flexGrow).toBe("0");
    const handles = container.querySelectorAll<HTMLElement>("[data-panel-resize-handle-id]");
    const agentHandle = handles[handles.length - 1];
    expect(agentHandle).toHaveAttribute("tabindex", "-1");
    fireEvent.click(screen.getByTestId("topbar-agent"));
    await waitFor(() => expectAgentOpen());
    expect(panel).not.toHaveAttribute("aria-hidden");
    expect(Number((panel.parentElement as HTMLElement).style.flexGrow)).toBeGreaterThan(0);
    expect(agentHandle).toHaveAttribute("tabindex", "0");
  });

  it("legacy ?view=agent opens the panel once, then drops `view` from the URL", async () => {
    seed();
    render(<Workbench sessionId="s1" legacyView="agent" />);
    await waitFor(() => expectAgentOpen());
    expect(replace).toHaveBeenCalledWith("/w/s1", { scroll: false });
    expect(useWorkbenchUiStore.getState().perSession.s1.chatOpen).toBe(true);
  });

  it("legacy ?view=ide is dropped from the URL without opening anything", async () => {
    seed();
    render(<Workbench sessionId="s1" legacyView="ide" threadId={null} />);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/w/s1", { scroll: false }));
    expectAgentClosed();
  });

  it("a ?chat= link opens the panel on that chat", async () => {
    seed([{ id: "t1" }]);
    render(<Workbench sessionId="s1" threadId="t1" />);
    await waitFor(() => expectAgentOpen());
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

describe("Workbench: Runs section in the left column", () => {
  const panelGrow = (id: string) =>
    Number((document.querySelector(`[data-panel-id="${id}"]`) as HTMLElement).style.flexGrow);

  it("collapse/expand keeps ONE RunsSection mounted and a valid layout in both states", async () => {
    const warn = vi.spyOn(console, "warn");
    const error = vi.spyOn(console, "error");
    try {
      seed();
      runsMounts.n = 0;
      render(<Workbench sessionId="s1" />);
      await waitFor(() => expect(useStore.getState().currentSession?.id).toBe("s1"));
      expect(screen.getAllByTestId("stub-runs")).toHaveLength(1);
      expect(panelGrow("explorer") + panelGrow("runs")).toBeCloseTo(100, 1);
      expect(panelGrow("runs")).toBeCloseTo(38, 1);

      act(() => useWorkbenchUiStore.getState().setRunsCollapsed("s1", true));
      await waitFor(() => expect(panelGrow("runs")).toBeLessThan(12));
      expect(panelGrow("explorer") + panelGrow("runs")).toBeCloseTo(100, 1);
      expect(screen.getAllByTestId("stub-runs")).toHaveLength(1);

      act(() => useWorkbenchUiStore.getState().setRunsCollapsed("s1", false));
      await waitFor(() => expect(panelGrow("runs")).toBeCloseTo(38, 1));
      expect(runsMounts.n).toBe(1);

      const layoutComplaints = [...warn.mock.calls, ...error.mock.calls]
        .map((c) => String(c[0]))
        .filter((m) => /layout|resize handle|Panel/i.test(m));
      expect(layoutComplaints).toEqual([]);
    } finally {
      warn.mockRestore();
      error.mockRestore();
    }
  });

  it("a session that rests collapsed opens with a valid layout", async () => {
    const warn = vi.spyOn(console, "warn");
    try {
      seed();
      useWorkbenchUiStore.getState().setRunsCollapsed("s1", true);
      useStore.setState({ currentSession: { id: "s1", name: "s1" } as never });
      render(<Workbench sessionId="s1" />);
      await waitFor(() => expect(panelGrow("runs")).toBeLessThan(12));
      expect(panelGrow("explorer") + panelGrow("runs")).toBeCloseTo(100, 1);
      expect(warn.mock.calls.map((c) => String(c[0])).filter((m) => /Invalid layout/.test(m))).toEqual([]);
    } finally {
      warn.mockRestore();
    }
  });
});
