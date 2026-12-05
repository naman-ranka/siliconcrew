// What a workspace shows when you arrive in it (IDE view).
//
// A workspace with any run (finished or live) opens on its design report — the Vivado
// "Project Summary" equivalent — instead of "Nothing open". The rule is
// deliberately narrow so it never fights the user:
//   - only when NO tab is open (a persisted/restored tab always wins),
//   - only when the workspace has at least one run (no runs → today's empty
//     state, the report would only say "nothing yet"),
//   - decided ONCE per arrival by the caller (Workbench keys it by session
//     id), so a runs refresh never re-fires it and a report the user closed
//     stays closed for the rest of that visit.

import { useStore } from "@/lib/store";
import { useWorkbenchUiStore } from "@/lib/workbenchUiStore";
import { openArtifact } from "@/lib/openArtifact";
import { takePendingFirstPrompt } from "@/lib/firstPrompt";

/** Open the design report if the arrival rule holds. Returns whether it did. */
export function openReportOnArrival(sessionId: string): boolean {
  const { currentSession, runs } = useStore.getState();
  if (currentSession?.id !== sessionId) return false; // switched away meanwhile
  if (!runs || runs.length === 0) return false;
  const ui = useWorkbenchUiStore.getState().perSession[sessionId];
  if (ui && ui.openTabs.length > 0) return false;
  openArtifact(sessionId, "report");
  return true;
}

/**
 * Everything that happens ONCE when a workspace has finished loading, called
 * by the Workbench load effect. `arrived` is the caller's per-mount record of
 * the session it last decided for: Workbench stays mounted across
 * /w/A → /w/B, so it is keyed by id — B is a new arrival, while a thread-only
 * URL change, a runs refresh, or the user closing the report is not.
 */
export function arriveAtWorkspace(
  sessionId: string,
  view: "agent" | "ide",
  arrived: { current: string | null }
): void {
  if (arrived.current === sessionId) return;
  if (useStore.getState().currentSession?.id !== sessionId) return;
  arrived.current = sessionId;
  // Launcher prompt-first start: the composer's text becomes this new
  // workspace's first message, sent the ordinary way now that the session,
  // its threads and history have loaded (lib/firstPrompt).
  const firstPrompt = takePendingFirstPrompt(sessionId);
  if (firstPrompt) useStore.getState().sendMessage(firstPrompt);
  // The Agent view's artifact panel already has a home (the Runs/Files
  // index); only the IDE centre needs a first tab.
  if (view === "ide") openReportOnArrival(sessionId);
}
