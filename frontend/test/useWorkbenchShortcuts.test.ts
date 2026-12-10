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
vi.mock("@/lib/commands", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/commands")>()),
  runCommand: vi.fn(),
}));

import { useWorkbenchShortcuts } from "@/hooks/useWorkbenchShortcuts";
import { useWorkbenchUiStore } from "@/lib/workbenchUiStore";
import { useStore } from "@/lib/store";
import { runCommand } from "@/lib/commands";

const press = (key: string, target?: EventTarget) => {
  const event = new KeyboardEvent("keydown", { key, metaKey: true, bubbles: true });
  (target ?? window).dispatchEvent(event);
};

beforeEach(() => {
  vi.mocked(runCommand).mockClear();
  useWorkbenchUiStore.setState({
    perSession: {},
    paletteOpen: false,
    quickOpenOpen: false,
    quickSwitchOpen: false,
    commandModal: null,
  });
});

/** Dispatch a keydown on `target` (default window); returns the event. */
const key = (init: KeyboardEventInit, target?: EventTarget) => {
  const ev = new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init });
  (target ?? window).dispatchEvent(ev);
  return ev;
};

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

// bench-ui PR 2 (A12): the run shortcuts are ⌥L / ⌥S / ⌥Y, matched on e.code
// so macOS ⌥-characters (ß, ¬, ¥) work; ⌘L/⌘R/⌘Y go back to the browser.
describe("useWorkbenchShortcuts: ⌥ run commands", () => {
  beforeEach(() => useStore.setState({ currentSession: { id: "s1" } as never }));

  it("⌥L lints, ⌥S simulates, ⌥Y synthesizes — by e.code, whatever character ⌥ typed", () => {
    const { unmount } = renderHook(() => useWorkbenchShortcuts());
    const l = key({ key: "¬", code: "KeyL", altKey: true });
    const s = key({ key: "ß", code: "KeyS", altKey: true });
    const y = key({ key: "¥", code: "KeyY", altKey: true });
    expect(vi.mocked(runCommand).mock.calls.map((c) => c[0])).toEqual(["lint", "sim", "synth"]);
    // preventDefault: Firefox would open its menu bar on Alt+S.
    expect([l, s, y].every((e) => e.defaultPrevented)).toBe(true);
    unmount();
  });

  it("claims only a PLAIN ⌥: ⌥⇧, ⌃⌥ (AltGr) and ⌘⌥ fall through", () => {
    const { unmount } = renderHook(() => useWorkbenchShortcuts());
    for (const extra of [{ shiftKey: true }, { ctrlKey: true }, { metaKey: true }]) {
      const ev = key({ key: "s", code: "KeyS", altKey: true, ...extra });
      expect(ev.defaultPrevented).toBe(false);
    }
    expect(runCommand).not.toHaveBeenCalled();
    unmount();
  });

  it("never fires while typing in an editable field", () => {
    const { unmount } = renderHook(() => useWorkbenchShortcuts());
    const input = document.createElement("textarea");
    document.body.appendChild(input);
    const ev = key({ key: "ß", code: "KeyS", altKey: true }, input);
    expect(ev.defaultPrevented).toBe(false);
    expect(runCommand).not.toHaveBeenCalled();
    input.remove();
    unmount();
  });

  it("⌘L / ⌘R / ⌘Y are NOT claimed (reload, address bar, history stay the browser's)", () => {
    const { unmount } = renderHook(() => useWorkbenchShortcuts());
    for (const k of ["l", "r", "y"]) {
      const ev = key({ key: k, metaKey: true });
      expect(ev.defaultPrevented, `⌘${k}`).toBe(false);
    }
    expect(runCommand).not.toHaveBeenCalled();
    unmount();
  });

  it("an unbound ⌥ letter falls through", () => {
    const { unmount } = renderHook(() => useWorkbenchShortcuts());
    expect(key({ key: "å", code: "KeyA", altKey: true }).defaultPrevented).toBe(false);
    unmount();
  });
});

describe("useWorkbenchShortcuts: ⌘I agent panel", () => {
  beforeEach(() => useStore.setState({ currentSession: { id: "s1" } as never }));

  it("toggles the session's agent panel", () => {
    const { unmount } = renderHook(() => useWorkbenchShortcuts());
    key({ key: "i", metaKey: true });
    expect(useWorkbenchUiStore.getState().perSession.s1.chatOpen).toBe(true);
    key({ key: "i", metaKey: true });
    expect(useWorkbenchUiStore.getState().perSession.s1.chatOpen).toBe(false);
    unmount();
  });

  it("works from inside an editor and never reaches it (Monaco would italicize)", () => {
    const { unmount } = renderHook(() => useWorkbenchShortcuts());
    const editor = document.createElement("textarea");
    const seen = vi.fn();
    editor.addEventListener("keydown", seen);
    document.body.appendChild(editor);
    const ev = key({ key: "i", metaKey: true }, editor);
    expect(ev.defaultPrevented).toBe(true);
    expect(seen).not.toHaveBeenCalled();
    expect(useWorkbenchUiStore.getState().perSession.s1.chatOpen).toBe(true);
    editor.remove();
    unmount();
  });
});
