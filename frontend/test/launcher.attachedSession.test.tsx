import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import type { Session, TemplateSummary } from "@/types";

// Self-host attach (I4): the launcher shows an attached session's folder on its
// card, and the delete dialog says "detach" and that the folder is untouched.

let storeState: Record<string, unknown>;
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }) }));
vi.mock("@/lib/auth", () => ({ useAuth: () => ({ enabled: false, status: "anonymous", signIn: vi.fn() }) }));
vi.mock("@/lib/store", () => ({
  useStore: Object.assign((sel?: (s: unknown) => unknown) => (sel ? sel(storeState) : storeState), {
    getState: () => storeState,
    setState: (p: Record<string, unknown>) => Object.assign(storeState, p),
  }),
}));
vi.mock("@/lib/workbenchUiStore", () => ({
  useWorkbenchUiStore: Object.assign(() => ({}), {
    getState: () => ({ perSession: {}, setShell: vi.fn() }),
  }),
}));
vi.mock("@/components/branding/Hero", () => ({ Hero: () => <div /> }));
vi.mock("@/components/branding/LandingFooter", () => ({ LandingFooter: () => <div /> }));
vi.mock("@/components/branding/Logo", () => ({ Logo: () => <div /> }));
vi.mock("@/components/auth/AccountChip", () => ({ AccountChip: () => <div /> }));
vi.mock("@/components/workbench/ThemeToggle", () => ({ ThemeToggle: () => <div /> }));
vi.mock("@/components/launcher/CreateSessionModal", () => ({
  CreateSessionModal: () => <div data-testid="create-modal" />,
}));

import { Launcher } from "@/components/launcher/Launcher";

const session = (over: Partial<Session>): Session => ({
  id: "s",
  name: null,
  model_name: null,
  project_id: null,
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
  total_tokens: 0,
  total_cost: 0,
  thread_count: 0,
  ...over,
});

beforeEach(() => {
  storeState = {
    sessions: [
      session({ id: "uart", attached_root: "/home/me/projects/uart" }),
      session({ id: "plain" }),
    ],
    projects: [] as unknown[],
    sessionsLoading: false,
    sessionsError: null,
    loadSessions: vi.fn(),
    loadProjects: vi.fn(),
    deleteSession: vi.fn(),
    deleteProject: vi.fn(),
    renameSession: vi.fn(),
    renameProject: vi.fn(),
    createProject: vi.fn().mockResolvedValue({ id: "g1" }),
    moveSession: vi.fn(),
    templates: [] as TemplateSummary[],
    templatesError: null as string | null,
    loadTemplates: vi.fn(),
    forkTemplate: vi.fn(),
    pushToast: vi.fn(),
  };
});

function openDelete(name: string) {
  fireEvent.click(screen.getByRole("button", { name: `More actions for ${name}` }));
  fireEvent.click(screen.getByText("Delete"));
}

describe("Launcher — attached sessions", () => {
  it("shows the attached folder on the card, and nothing on a normal card", () => {
    render(<Launcher />);
    expect(screen.getByTestId("session-attached-uart").textContent).toBe("/home/me/projects/uart");
    expect(screen.queryByTestId("session-attached-plain")).toBeNull();
  });

  it("the delete dialog says detach and that the folder is not touched", () => {
    render(<Launcher />);
    openDelete("uart");
    const dialog = screen.getByRole("dialog");
    expect(dialog.textContent).toContain("Detach session");
    expect(dialog.textContent).toContain("/home/me/projects/uart");
    expect(dialog.textContent).toContain("not touched");
    expect(dialog.textContent).not.toContain("cannot be undone");
  });

  it("a normal session keeps the delete wording", () => {
    render(<Launcher />);
    openDelete("plain");
    const dialog = screen.getByRole("dialog");
    expect(dialog.textContent).toContain("Delete session");
    expect(dialog.textContent).toContain("cannot be undone");
  });
});
