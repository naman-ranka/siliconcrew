import { describe, it, expect, beforeEach, vi } from "vitest";

// Upload Verilog (Launcher) and the sign-in replay call performCreate without
// the create modal having loaded the model registry. performCreate must load
// it first, or a null defaultModel silently falls back to the hardcoded
// gemini model (wrong provider when only one API key is configured).
vi.mock("@/lib/api", () => ({
  projectsApi: { list: vi.fn().mockResolvedValue([]) },
  sessionsApi: {
    list: vi.fn().mockResolvedValue([]),
    get: vi.fn(),
    create: vi.fn(),
  },
  threadsApi: { list: vi.fn().mockResolvedValue([]) },
  chatApi: {},
  modelsApi: {
    list: vi.fn().mockResolvedValue({
      models: [{ id: "claude-sonnet-5-5", available: true }],
      default: "claude-sonnet-5-5",
    }),
  },
  workspaceApi: {},
  workbenchApi: {},
}));

import { useStore } from "@/lib/store";
import { modelsApi } from "@/lib/api";
import { performCreate } from "@/components/launcher/createSessionAction";

describe("performCreate model", () => {
  beforeEach(() => {
    useStore.setState({ models: [], defaultModel: null, modelsLoaded: false });
  });

  it("loads the registry and uses its default when nothing loaded it yet", async () => {
    const createSession = vi.fn().mockResolvedValue({ id: "s1" });
    useStore.setState({ createSession } as never);
    const id = await performCreate({ name: "uart", group: "" });
    expect(id).toBe("s1");
    expect(modelsApi.list).toHaveBeenCalled();
    expect(createSession).toHaveBeenCalledWith("uart", "claude-sonnet-5-5", null);
  });
});
