import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

// One workspace view by default: the create dialog no longer asks "Chat or
// IDE" — a new workspace opens in the Agent view.

const push = vi.fn();
const performCreate = vi.fn().mockResolvedValue("my_fifo");
vi.mock("@/lib/api", () => ({
  projectsApi: { list: vi.fn().mockResolvedValue([]) },
  modelsApi: { list: vi.fn().mockResolvedValue({ models: [], default: "x" }) },
  sessionsApi: {}, threadsApi: {}, chatApi: {}, workspaceApi: {}, workbenchApi: {},
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: vi.fn() }) }));
vi.mock("@/lib/auth", () => ({ useAuth: () => ({ enabled: false, status: "anonymous", signIn: vi.fn() }) }));
vi.mock("@/components/launcher/createSessionAction", () => ({ performCreate: (...a: unknown[]) => performCreate(...a) }));

import { CreateSessionModal } from "@/components/launcher/CreateSessionModal";

describe("CreateSessionModal — no Chat-or-IDE question", () => {
  it("creates and opens the workspace in the Agent view", async () => {
    render(<CreateSessionModal onClose={() => {}} />);
    expect(screen.queryByText("Start in")).toBeNull();
    expect(screen.queryByText("IDE")).toBeNull();
    fireEvent.change(screen.getByPlaceholderText(/Workspace name/), { target: { value: "my fifo" } });
    fireEvent.click(screen.getByRole("button", { name: /Create/ }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/w/my_fifo?view=agent"));
    expect(performCreate).toHaveBeenCalledWith(expect.objectContaining({ posture: "agent" }));
  });
});
