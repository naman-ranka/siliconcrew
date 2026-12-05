import { describe, it, expect, beforeEach, vi } from "vitest";
import { renderHook } from "@testing-library/react";

vi.mock("@/lib/api", () => ({
  projectsApi: {},
  sessionsApi: {},
  threadsApi: {},
  modelsApi: {},
  chatApi: {},
  workspaceApi: {},
  workbenchApi: {},
}));
vi.mock("@/lib/commands", () => ({ runCommand: vi.fn() }));

import { useWorkbenchShortcuts } from "@/hooks/useWorkbenchShortcuts";
import { useWorkbenchUiStore } from "@/lib/workbenchUiStore";
import { useStore } from "@/lib/store";
import { runCommand } from "@/lib/commands";

const press = (key: string, target?: EventTarget) => {
  const event = new KeyboardEvent("keydown", { key, metaKey: true, bubbles: true });
  (target ?? window).dispatchEvent(event);
};

beforeEach(() => {
  useWorkbenchUiStore.setState({
    paletteOpen: false,
    quickOpenOpen: false,
    quickSwitchOpen: false,
  });
});

describe("useWorkbenchShortcuts: ⌘O quick-switch", () => {
  it("⌘O opens the session quick-switch", () => {
    const { unmount } = renderHook(() => useWorkbenchShortcuts());
    press("o");
    expect(useWorkbenchUiStore.getState().quickSwitchOpen).toBe(true);
    unmount();
  });

  it("⌘O works while typing (navigation key, like ⌘K/⌘P)", () => {
    const { unmount } = renderHook(() => useWorkbenchShortcuts());
    const input = document.createElement("input");
    document.body.appendChild(input);
    press("o", input);
    expect(useWorkbenchUiStore.getState().quickSwitchOpen).toBe(true);
    input.remove();
    unmount();
  });

  it("⌘K opens the palette even from an editor that stops the event (Monaco's chord prefix)", () => {
    const { unmount } = renderHook(() => useWorkbenchShortcuts());
    const editor = document.createElement("textarea");
    editor.addEventListener("keydown", (e) => {
      e.preventDefault();
      e.stopPropagation();
    });
    document.body.appendChild(editor);
    press("k", editor);
    expect(useWorkbenchUiStore.getState().paletteOpen).toBe(true);
    editor.remove();
    unmount();
  });

  it("a plain 'o' (no modifier) does nothing", () => {
    const { unmount } = renderHook(() => useWorkbenchShortcuts());
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "o", bubbles: true }));
    expect(useWorkbenchUiStore.getState().quickSwitchOpen).toBe(false);
    unmount();
  });

  it("⌘⇧O stays with the browser (only plain mod-combos are claimed)", () => {
    const { unmount } = renderHook(() => useWorkbenchShortcuts());
    window.dispatchEvent(
      new KeyboardEvent("keydown", { key: "o", metaKey: true, shiftKey: true, bubbles: true })
    );
    expect(useWorkbenchUiStore.getState().quickSwitchOpen).toBe(false);
    unmount();
  });
});

// S4: the agent posture claims ONLY viewing keys (⌘P/⌘O) plus ⌘K, which
// routes to the IDE view with the palette open — no palette of its own, no
// run shortcuts, no dock toggle (revision 3: prompt + view only). Wave 8:
// agent ⌘O toggles the NAV RAIL (the rail is the switcher in this posture;
// the QuickSwitch modal is IDE-only).
describe("useWorkbenchShortcuts: agent scope", () => {
  it("⌘P quick-opens; ⌘O toggles the nav rail (not QuickSwitch)", () => {
    const { unmount } = renderHook(() => useWorkbenchShortcuts("agent"));
    press("p");
    expect(useWorkbenchUiStore.getState().quickOpenOpen).toBe(true);
    press("o");
    expect(useWorkbenchUiStore.getState().navRailOpen).toBe(true);
    expect(useWorkbenchUiStore.getState().quickSwitchOpen).toBe(false);
    press("o");
    expect(useWorkbenchUiStore.getState().navRailOpen).toBe(false);
    unmount();
  });

  it("⌘K switches to the IDE view through the URL, remembers it, and opens the palette there", () => {
    useStore.setState({ currentSession: { id: "s1" } as never, activeThreadId: "t9" } as never);
    useWorkbenchUiStore.setState({ perSession: {} });
    const router = { replace: vi.fn() };
    const { unmount } = renderHook(() => useWorkbenchShortcuts("agent", true, router));
    const event = new KeyboardEvent("keydown", { key: "k", metaKey: true, bubbles: true, cancelable: true });
    window.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
    // Same route the top-bar toggle takes: the URL changes, the store follows.
    expect(router.replace).toHaveBeenCalledWith("/w/s1?chat=t9&view=ide");
    expect(useWorkbenchUiStore.getState().perSession.s1?.shell).toBe("ide");
    // The IDE mounts CommandPalette, which renders from this flag.
    expect(useWorkbenchUiStore.getState().paletteOpen).toBe(true);
    unmount();
  });

  it("⌘K with no session arms nothing (no stale palette later)", () => {
    useStore.setState({ currentSession: null } as never);
    const router = { replace: vi.fn() };
    const { unmount } = renderHook(() => useWorkbenchShortcuts("agent", true, router));
    press("k");
    expect(router.replace).not.toHaveBeenCalled();
    expect(useWorkbenchUiStore.getState().paletteOpen).toBe(false);
    unmount();
  });

  it("⌘E does not open the retry modal", () => {
    useStore.setState({ currentSession: { id: "s1" } as never });
    const { unmount } = renderHook(() => useWorkbenchShortcuts("agent"));
    press("e");
    expect(useWorkbenchUiStore.getState().commandModal).toBeNull();
    unmount();
  });

  it("⌘L/⌘R/⌘Y never invoke commands in the agent shell", () => {
    useStore.setState({ currentSession: { id: "s1" } as never });
    const { unmount } = renderHook(() => useWorkbenchShortcuts("agent"));
    press("l");
    press("r");
    press("y");
    expect(runCommand).not.toHaveBeenCalled();
    unmount();
  });
});
