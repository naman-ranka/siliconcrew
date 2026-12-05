import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import type { TemplateSummary } from "@/types";

// Phase 2 item B: /examples lists the template summaries as a table straight
// from the store's existing slice, opens the existing preview on a row, keeps
// the honest-offline Retry, and never blanks a cached list (SWR).

const push = vi.fn();
const loadTemplates = vi.fn();
let storeState: Record<string, unknown>;
let authState: Record<string, unknown>;

vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: vi.fn() }) }));
vi.mock("@/lib/auth", () => ({ useAuth: () => authState }));
vi.mock("@/lib/store", () => ({
  useStore: Object.assign((sel?: (s: unknown) => unknown) => (sel ? sel(storeState) : storeState), {
    getState: () => storeState,
  }),
}));
vi.mock("@/lib/workbenchUiStore", () => ({
  useWorkbenchUiStore: Object.assign(() => ({}), { getState: () => ({ perSession: {} }) }),
}));
// The preview is the existing component (its own tests cover its insides);
// stub it to a fork button so this test isolates the page's wiring.
vi.mock("@/components/launcher/TemplatePreview", () => ({
  TemplatePreview: ({
    template,
    onFork,
  }: {
    template: TemplateSummary;
    onFork: (id: string) => Promise<void>;
  }) => (
    <div data-testid="template-preview">
      {template.name}
      <button type="button" data-testid="fork-template" onClick={() => void onFork(template.id)}>
        Fork
      </button>
    </div>
  ),
}));

import { ExamplesPage } from "@/components/examples/ExamplesPage";

const UART: TemplateSummary = {
  id: "uart_flagship",
  name: "Full-duplex UART (flagship, spec to GDS)",
  description: "d",
  highlights: ["GDSII on sky130hd: 303 cells", "Timing met at 100 MHz"],
  top_module: "uart_top",
  platform: "sky130hd",
  source_note: null,
  file_count: 210,
  run_count: 10,
};
const FIFO: TemplateSummary = {
  id: "sync_fifo",
  name: "Synchronous FIFO",
  description: "d",
  highlights: [],
  top_module: null,
  platform: null,
  source_note: null,
  file_count: 12,
  run_count: 2,
};

const BASE = {
  templates: [] as TemplateSummary[],
  templatesError: null as string | null,
  templatesLoading: false,
  loadTemplates,
  forkTemplate: vi.fn(),
};

beforeEach(() => {
  push.mockReset();
  loadTemplates.mockReset();
  loadTemplates.mockResolvedValue(undefined);
  sessionStorage.clear();
  authState = { enabled: false, status: "anonymous", signIn: vi.fn() };
  storeState = { ...BASE };
});

describe("/examples", () => {
  it("lists every template as a row with the summary's own fields", () => {
    storeState = { ...BASE, templates: [UART, FIFO] };
    render(<ExamplesPage />);
    expect(loadTemplates).toHaveBeenCalled();
    const row = screen.getByTestId("example-row-uart_flagship");
    const cells = within(row).getAllByRole("cell").map((c) => c.textContent);
    expect(cells).toEqual([
      UART.name,
      "uart_top",
      "sky130hd",
      "210",
      "10",
      "GDSII on sky130hd: 303 cells", // the FIRST highlight only
    ]);
    // Missing fields read as a dash, never an invented value.
    const fifo = within(screen.getByTestId("example-row-sync_fifo")).getAllByRole("cell");
    expect(fifo[1].textContent).toBe("—");
    expect(fifo[2].textContent).toBe("—");
    expect(fifo[5].textContent).toBe("—");
    expect(screen.getByText(/2 finished designs/)).toBeInTheDocument();
  });

  it("a row opens the existing preview; Fork routes into the new workspace", async () => {
    const forkTemplate = vi.fn().mockResolvedValue("uart-fork");
    storeState = { ...BASE, templates: [UART], forkTemplate };
    render(<ExamplesPage />);
    fireEvent.click(screen.getByTestId("example-row-uart_flagship"));
    expect(screen.getByTestId("template-preview")).toHaveTextContent(UART.name);
    fireEvent.click(screen.getByTestId("fork-template"));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/w/uart-fork?view=agent"));
    expect(forkTemplate).toHaveBeenCalledWith("uart_flagship");
  });

  it("gallery unreachable with nothing cached → honest panel with Retry", () => {
    storeState = { ...BASE, templatesError: "Template gallery is unreachable" };
    render(<ExamplesPage />);
    expect(screen.getByTestId("examples-unavailable")).toBeInTheDocument();
    expect(screen.queryByTestId("examples-table")).not.toBeInTheDocument();
    loadTemplates.mockClear();
    fireEvent.click(screen.getByTestId("retry-templates"));
    expect(loadTemplates).toHaveBeenCalledTimes(1);
  });

  it("a failed refresh keeps the cached table (SWR), no offline panel", () => {
    storeState = { ...BASE, templates: [UART], templatesError: "unreachable" };
    render(<ExamplesPage />);
    expect(screen.getByTestId("examples-table")).toBeInTheDocument();
    expect(screen.queryByTestId("examples-unavailable")).not.toBeInTheDocument();
  });

  it("before the first answer shows a loading skeleton, after it an honest empty line", async () => {
    let resolve: () => void = () => {};
    loadTemplates.mockReturnValue(new Promise<void>((r) => (resolve = r)));
    render(<ExamplesPage />);
    expect(screen.getByTestId("examples-loading")).toBeInTheDocument();
    expect(screen.queryByTestId("examples-empty")).not.toBeInTheDocument();
    resolve();
    expect(await screen.findByTestId("examples-empty")).toBeInTheDocument();
  });

  it("Back returns to the launcher", () => {
    render(<ExamplesPage />);
    fireEvent.click(screen.getByTestId("examples-back"));
    expect(push).toHaveBeenCalledWith("/");
  });

  it("replays a signed-out fork when sign-in completes on this page (GIS: no navigation)", async () => {
    const forkTemplate = vi.fn().mockResolvedValue("alu-fork");
    storeState = { ...BASE, templates: [UART], forkTemplate };
    sessionStorage.setItem(
      "sc-auth-intent",
      JSON.stringify({ intent: { kind: "fork", templateId: "alu4" }, at: Date.now() })
    );
    authState = { enabled: true, status: "signed_in", signIn: vi.fn() };
    render(<ExamplesPage />);
    await waitFor(() => expect(push).toHaveBeenCalledWith("/w/alu-fork?view=agent"));
    expect(forkTemplate).toHaveBeenCalledWith("alu4");
    expect(sessionStorage.getItem("sc-auth-intent")).toBeNull();
  });
});
