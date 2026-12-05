import { beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "@testing-library/react";

// The legacy /workbench shim sends you to the last session you had open — in
// the view you last used there (the per-session shell), not always the
// default view.

const replace = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace }) }));

import WorkbenchRedirect from "@/app/workbench/page";
import { useWorkbenchUiStore } from "@/lib/workbenchUiStore";

beforeEach(() => {
  replace.mockReset();
  useWorkbenchUiStore.setState({ perSession: {}, lastSessionId: null });
});

describe("/workbench legacy redirect", () => {
  it("keeps the stored per-session shell", () => {
    useWorkbenchUiStore.setState({ lastSessionId: "fifo" });
    useWorkbenchUiStore.getState().setShell("fifo", "ide");
    render(<WorkbenchRedirect />);
    expect(replace).toHaveBeenCalledWith("/w/fifo?view=ide");
  });

  it("no stored shell: the bare URL (the default view)", () => {
    useWorkbenchUiStore.setState({ lastSessionId: "fifo" });
    render(<WorkbenchRedirect />);
    expect(replace).toHaveBeenCalledWith("/w/fifo");
  });

  it("no last session: home", () => {
    render(<WorkbenchRedirect />);
    expect(replace).toHaveBeenCalledWith("/");
  });
});
