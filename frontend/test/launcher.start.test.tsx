import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { takePendingFirstPrompt, clearPendingFirstPrompt } from "@/lib/firstPrompt";
import { workspaceNameFromPrompt, uniqueName } from "@/components/launcher/util";
import { REPO_URL } from "@/components/branding/links";

// Phase 2 item A: the launcher is start-first. The composer creates a
// workspace named from the prompt on the default model, opens it in the Agent
// view, and parks the prompt for the workbench to send; the marketing hero and
// the examples gallery are gone (examples live at /examples).

const push = vi.fn();
let storeState: Record<string, unknown>;
const setShell = vi.fn();
let perSession: Record<string, { shell?: "agent" | "ide" }> = {};

vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: vi.fn() }) }));
vi.mock("@/lib/auth", () => ({
  useAuth: () => ({ enabled: false, status: "anonymous", signIn: vi.fn() }),
}));
vi.mock("@/lib/store", () => ({
  useStore: Object.assign((sel?: (s: unknown) => unknown) => (sel ? sel(storeState) : storeState), {
    getState: () => storeState,
    setState: (p: Record<string, unknown>) => Object.assign(storeState, p),
  }),
}));
vi.mock("@/lib/workbenchUiStore", () => ({
  useWorkbenchUiStore: Object.assign(() => ({}), {
    getState: () => ({ perSession, setShell }),
  }),
}));
vi.mock("@/components/auth/AccountChip", () => ({ AccountChip: () => <div /> }));
vi.mock("@/components/workbench/ThemeToggle", () => ({ ThemeToggle: () => <div /> }));
vi.mock("@/components/launcher/CreateSessionModal", () => ({
  CreateSessionModal: () => <div data-testid="create-modal" />,
}));

import { Launcher } from "@/components/launcher/Launcher";

const conflict = () => Object.assign(new Error("Session 'x' already exists."), { status: 409 });

const BASE = {
  sessions: [] as unknown[],
  projects: [] as unknown[],
  sessionsLoading: false,
  sessionsError: null,
  loadSessions: vi.fn(),
  loadProjects: vi.fn(),
  deleteSession: vi.fn(),
  deleteProject: vi.fn(),
  renameSession: vi.fn(),
  renameProject: vi.fn(),
  createProject: vi.fn(),
  moveSession: vi.fn(),
  models: [{ id: "claude-sonnet-5-5", label: "Claude Sonnet 5.5", provider: "anthropic", available: true }],
  defaultModel: "claude-sonnet-5-5" as string | null,
  loadModels: vi.fn(),
  createSession: vi.fn(),
};

const SESSION = {
  id: "sync_fifo_8x8",
  name: "sync_fifo_8x8",
  model_name: "claude-sonnet-5-5",
  project_id: null,
  created_at: "2026-12-05T10:00:00Z",
  updated_at: "2026-12-05T10:00:00Z",
  total_tokens: 0,
  total_cost: 0,
  thread_count: 1,
};

const PROMPT = "An 8-deep synchronous FIFO with full/empty flags, 100 MHz on sky130hd";

function typeAndStart(text: string, viaEnter = false) {
  const box = screen.getByLabelText(/Describe the block/i);
  fireEvent.change(box, { target: { value: text } });
  if (viaEnter) fireEvent.keyDown(box, { key: "Enter" });
  else fireEvent.click(screen.getByTestId("prompt-start"));
}

beforeEach(() => {
  push.mockReset();
  setShell.mockReset();
  perSession = {};
  clearPendingFirstPrompt();
  storeState = { ...BASE, createSession: vi.fn() };
});

describe("Launcher — start first", () => {
  it("leads with the question and the composer, and states the default model", () => {
    render(<Launcher />);
    expect(screen.getByRole("heading", { name: "What are you building?" })).toBeInTheDocument();
    expect(screen.getByTestId("prompt-composer")).toBeInTheDocument();
    expect(screen.getByText("Claude Sonnet 5.5")).toBeInTheDocument();
    // Start is disabled until there is something to start.
    expect(screen.getByTestId("prompt-start")).toBeDisabled();
  });

  it("Enter creates a workspace named from the prompt and opens it in the Agent view with the prompt parked", async () => {
    const createSession = vi.fn().mockResolvedValue({ id: "8_deep_synchronous_fifo" });
    storeState = { ...BASE, createSession };
    render(<Launcher />);
    typeAndStart(PROMPT, true);
    await waitFor(() => expect(push).toHaveBeenCalledWith("/w/8_deep_synchronous_fifo?view=agent"));
    expect(createSession).toHaveBeenCalledWith("8_deep_synchronous_fifo", "claude-sonnet-5-5", null);
    expect(setShell).toHaveBeenCalledWith("8_deep_synchronous_fifo", "agent");
    expect(takePendingFirstPrompt("8_deep_synchronous_fifo")).toBe(PROMPT);
  });

  it("Shift+Enter is a newline, not a start", () => {
    const createSession = vi.fn();
    storeState = { ...BASE, createSession };
    render(<Launcher />);
    const box = screen.getByLabelText(/Describe the block/i);
    fireEvent.change(box, { target: { value: PROMPT } });
    fireEvent.keyDown(box, { key: "Enter", shiftKey: true });
    expect(createSession).not.toHaveBeenCalled();
  });

  it("picks a free name against the loaded list, and retries the next suffix on a 409", async () => {
    const createSession = vi
      .fn()
      .mockRejectedValueOnce(conflict())
      .mockResolvedValueOnce({ id: "8_deep_synchronous_fifo_3" });
    storeState = {
      ...BASE,
      createSession,
      sessions: [{ ...SESSION, id: "8_deep_synchronous_fifo", name: "8_deep_synchronous_fifo" }],
    };
    render(<Launcher />);
    typeAndStart(PROMPT);
    await waitFor(() => expect(push).toHaveBeenCalledWith("/w/8_deep_synchronous_fifo_3?view=agent"));
    expect(createSession.mock.calls.map((c) => c[0])).toEqual([
      "8_deep_synchronous_fifo_2",
      "8_deep_synchronous_fifo_3",
    ]);
  });

  it("loads the model registry first when the default is not known yet", async () => {
    const createSession = vi.fn().mockResolvedValue({ id: "counter" });
    const loadModels = vi.fn(async () => {
      storeState.defaultModel = "claude-sonnet-5-5";
    });
    storeState = { ...BASE, createSession, loadModels, defaultModel: null, models: [] };
    render(<Launcher />);
    typeAndStart("a counter");
    await waitFor(() => expect(createSession).toHaveBeenCalledWith("counter", "claude-sonnet-5-5", null));
  });

  it("a failed create keeps the text and says why; nothing is parked", async () => {
    const createSession = vi.fn().mockRejectedValue(new Error("Quota exceeded"));
    storeState = { ...BASE, createSession };
    render(<Launcher />);
    typeAndStart(PROMPT);
    expect(await screen.findByText("Quota exceeded")).toBeInTheDocument();
    expect(screen.getByLabelText(/Describe the block/i)).toHaveValue(PROMPT);
    expect(push).not.toHaveBeenCalled();
    expect(takePendingFirstPrompt("8_deep_synchronous_fifo")).toBeNull();
  });

  it("secondary actions: Empty workspace opens the create modal; Start from an example goes to /examples", () => {
    render(<Launcher />);
    fireEvent.click(screen.getByTestId("launcher-empty-workspace"));
    expect(screen.getByTestId("create-modal")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("launcher-open-examples"));
    expect(push).toHaveBeenCalledWith("/examples");
  });
});

describe("Launcher — no pitch, no gallery", () => {
  it("empty account: the composer plus one quiet line to the examples; no hero, no gallery", () => {
    render(<Launcher />);
    const line = screen.getByTestId("launcher-empty");
    expect(line).toHaveTextContent(/No workspaces yet/);
    fireEvent.click(within(line).getByRole("button", { name: /open a finished example/i }));
    expect(push).toHaveBeenCalledWith("/examples");
    expect(screen.queryByTestId("examples-section")).not.toBeInTheDocument();
    expect(screen.queryByText(/autonomous LLM agent/i)).not.toBeInTheDocument();
  });

  it("with workspaces: they follow the composer, Recent/Grouped still switch", () => {
    storeState = { ...BASE, sessions: [SESSION] };
    render(<Launcher />);
    expect(screen.getByText("sync_fifo_8x8")).toBeInTheDocument();
    expect(screen.queryByTestId("launcher-empty")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Grouped/ }));
    expect(screen.getByText("Ungrouped")).toBeInTheDocument();
  });

  it("opening a workspace with no stored view lands in the Agent view; a stored IDE preference wins", () => {
    storeState = { ...BASE, sessions: [SESSION] };
    const { unmount } = render(<Launcher />);
    fireEvent.doubleClick(screen.getByText("sync_fifo_8x8"));
    expect(push).toHaveBeenLastCalledWith("/w/sync_fifo_8x8?view=agent");
    unmount();
    perSession = { sync_fifo_8x8: { shell: "ide" } };
    render(<Launcher />);
    fireEvent.doubleClick(screen.getByText("sync_fifo_8x8"));
    expect(push).toHaveBeenLastCalledWith("/w/sync_fifo_8x8?view=ide");
  });

  it("GitHub and Issues live in the footer, not the header", () => {
    render(<Launcher />);
    const footer = screen.getByTestId("landing-footer");
    expect(within(footer).getByRole("link", { name: /GitHub/i })).toHaveAttribute("href", REPO_URL);
    expect(screen.queryByRole("link", { name: "GitHub repository" })).not.toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: /GitHub/i })).toHaveLength(1);
    // Kept in the header: Skills, Settings. One empty-workspace door, by the composer.
    expect(screen.queryByRole("button", { name: /New session/ })).not.toBeInTheDocument();
    expect(screen.getByTestId("launcher-empty-workspace")).toBeInTheDocument();
    expect(screen.getByTestId("open-skills")).toBeInTheDocument();
    expect(screen.getByTestId("open-settings")).toBeInTheDocument();
  });
});

describe("workspaceNameFromPrompt", () => {
  it.each([
    [PROMPT, "8_deep_synchronous_fifo"],
    ["Design a UART transmitter at 115200 baud", "uart_transmitter_at_115200_baud"],
    ["Please build me an AES S-box", "aes_s_box"],
    ["I want a 4x4 array multiplier", "4x4_array_multiplier"],
    ["  ???  ", "untitled"],
    ["the", "untitled"],
    ["I'd like a FIFO with flags", "fifo_with_flags"],
    ["I'm building an SPI master", "spi_master"],
  ])("%s → %s", (prompt, name) => {
    expect(workspaceNameFromPrompt(prompt)).toBe(name);
  });

  it("caps the length so the workspace dir stays readable", () => {
    const name = workspaceNameFromPrompt("supercalifragilistic expialidocious pipelined multiplier accumulator unit");
    expect(name.length).toBeLessThanOrEqual(40);
    expect(name).toMatch(/^[a-z0-9_]+$/);
  });

  it("uniqueName suffixes past taken names", () => {
    expect(uniqueName("fifo", new Set())).toBe("fifo");
    expect(uniqueName("fifo", new Set(["fifo", "fifo_2"]))).toBe("fifo_3");
  });
});
