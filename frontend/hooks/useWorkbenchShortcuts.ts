"use client";

import { useEffect } from "react";
import { useStore } from "@/lib/store";
import { emptySessionUi, useWorkbenchUiStore } from "@/lib/workbenchUiStore";
import { ALT_CODE_COMMANDS, runCommand } from "@/lib/commands";

// Workbench global shortcuts (mounted only by Workbench — the `/` Launcher
// has no global shortcuts). Scopes:
//   "workbench" — full set:
//       ⌘K command palette · ⌘O session quick-switch · ⌘P quick-open ·
//       ⌘J toggle the Activity dock · ⌘I toggle the agent panel ·
//       ⌘E retry-P&R modal ·
//       ⌥L lint · ⌥S simulate · ⌥Y synthesize (from COMMANDS[...].keys)
//   "recovery"  — the deep-link failure screen: ⌘O only.
//
// ⌘K/⌘O/⌘P/⌘J/⌘I work even while typing (navigation, not text editing); the
// run shortcuts don't, so typing in the chat never lints. Browser keys stay
// the browser's: ⌘R reloads, ⌘L focuses the address bar, ⌘Y is history.
//
// The run keys are ⌥ + letter matched on `e.code` (KeyL/KeyS/KeyY), not
// `e.key`: on macOS ⌥S types "ß", so `e.key` never reads "s". Only a plain ⌥
// (no ⌘/Ctrl/⇧) is claimed — AltGr (Ctrl+Alt on Windows) and ⌥⇧ stay
// untouched. Labels are QWERTY key positions (`e.code` is layout-independent).

export type Scope = "workbench" | "recovery";

const ALWAYS_KEYS = new Set(["k", "o", "p", "j", "i"]);

/** Keys each narrowed scope claims. Everything outside the set falls through
 *  to the browser untouched — the scope must never claim a key whose target
 *  it does not mount, or the keypress arms a store flag that pops a stale
 *  overlay on the NEXT session (and, for the run keys, silently dispatches
 *  work against whatever session the store still holds). */
const SCOPE_KEYS: Record<Exclude<Scope, "workbench">, Set<string>> = {
  // The deep-link failure screen mounts QuickSwitch and nothing else, so ⌘O
  // is the ONLY key it may claim. The run keys would lint/sim/synth the
  // previously-loaded session; ⌘K/⌘P would arm overlays that are not there.
  recovery: new Set(["o"]),
};

function isEditable(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  if (!el) return false;
  return el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.isContentEditable;
}

export function useWorkbenchShortcuts(scope: Scope = "workbench", enabled: boolean = true): void {
  useEffect(() => {
    if (!enabled) return;
    const onKeyDown = (e: KeyboardEvent) => {
      // ⌥ + letter: the run commands. Plain ⌥ only.
      if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey) {
        if (scope !== "workbench") return;
        const id = ALT_CODE_COMMANDS[e.code];
        if (!id || isEditable(e.target)) return;
        if (!useStore.getState().currentSession) return;
        // preventDefault: Firefox opens its menu bar on Alt+S otherwise.
        e.preventDefault();
        void runCommand(id);
        return;
      }

      const mod = e.metaKey || e.ctrlKey;
      // Plain mod-combos only: ⌘⇧P (print), ⌘⇧R (hard reload), ⌥-combos etc.
      // stay with the browser.
      if (!mod || e.shiftKey || e.altKey) return;
      const key = e.key.toLowerCase();
      // Narrowed scopes claim only the keys whose targets they mount.
      if (scope !== "workbench" && !SCOPE_KEYS[scope].has(key)) return;
      if (isEditable(e.target) && !ALWAYS_KEYS.has(key)) return;

      const ui = useWorkbenchUiStore.getState();
      const session = useStore.getState().currentSession;

      switch (key) {
        case "k":
          e.preventDefault();
          ui.setPaletteOpen(true);
          return;
        case "o":
          // Shadows the browser's "open file" dialog on purpose while the
          // workbench is focused: the session quick-switch.
          e.preventDefault();
          ui.setQuickSwitchOpen(true);
          return;
        case "p":
          e.preventDefault();
          ui.setQuickOpenOpen(true);
          return;
        case "i": {
          // Toggle the agent panel. stopPropagation too: inside Monaco ⌘I
          // would otherwise reach the editor (capture phase runs first).
          if (!session) return;
          e.preventDefault();
          e.stopPropagation();
          const open = ui.perSession[session.id]?.chatOpen ?? emptySessionUi().chatOpen;
          ui.setChatOpen(session.id, !open);
          return;
        }
        case "j": {
          e.preventDefault();
          if (!session) return;
          const collapsed =
            ui.perSession[session.id]?.dockCollapsed ?? emptySessionUi().dockCollapsed;
          ui.setDockCollapsed(session.id, !collapsed);
          return;
        }
        case "e":
          if (!session) return;
          e.preventDefault();
          ui.setCommandModal("pnr");
          return;
      }
    };

    // CAPTURE phase: the Monaco editor handles ⌘K itself (its chord prefix)
    // and stops the event, so a bubble-phase window listener never saw ⌘K /
    // ⌘P / ⌘J pressed inside the editor — exactly where users type. The
    // navigation keys are documented to work while typing; capture makes that
    // true for editors that swallow keys, not just plain inputs.
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
    // `enabled` must re-run the effect: toggling true→false has to actually
    // unregister the listener (stale-effect bug, Wave 8 review F4).
  }, [scope, enabled]);
}
