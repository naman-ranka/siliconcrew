// What a workspace shows when you arrive in it, and when you first open its
// IDE view.
//
// A workspace with any run (finished or live) opens on its design report — the Vivado
// "Project Summary" equivalent — instead of "Nothing open". The rule is
// deliberately narrow so it never fights the user:
//   - only when NO tab is open (a persisted/restored tab always wins),
//   - only when the workspace has at least one run (no runs → today's empty
//     state, the report would only say "nothing yet"),
//   - decided ONCE per (session, IDE view) per visit: the first time the IDE
//     view shows during a visit — on arrival with ?view=ide, or on the first
//     switch to it from the Agent view (the default arrival). Workbench keys
//     it by session id, so a runs refresh or a second toggle never re-fires
//     it and a report the user closed stays closed for the rest of that visit.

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
 * Returns whether `sessionId` is (now) the arrived session.
 */
export function arriveAtWorkspace(
  sessionId: string,
  arrived: { current: string | null },
  view: "agent" | "ide" = "ide"
): boolean {
  if (arrived.current === sessionId) return true;
  if (useStore.getState().currentSession?.id !== sessionId) return false;
  arrived.current = sessionId;
  // Launcher prompt-first start: the composer's text becomes this new
  // workspace's first message, sent the ordinary way now that the session,
  // its threads and history have loaded (lib/firstPrompt).
  const firstPrompt = takePendingFirstPrompt(sessionId);
  if (firstPrompt) useStore.getState().sendMessage(firstPrompt);
  if (view === "agent") showAgentArrival(sessionId, !!firstPrompt);
  return true;
}

/**
 * Agent-view arrival at a workspace that already has results but an empty
 * chat (a forked example, a workspace driven only from the IDE or MCP): the
 * empty chat says nothing about the finished design, so slide the artifacts
 * panel open on the design report. A chat with history, a first prompt being
 * sent, no runs, or an already-open tab all leave the view as it is.
 */
export function showAgentArrival(sessionId: string, sentFirstPrompt: boolean): boolean {
  if (sentFirstPrompt) return false;
  const { currentSession, messages } = useStore.getState();
  if (currentSession?.id !== sessionId) return false;
  if ((messages?.length ?? 0) > 0) return false;
  if (!openReportOnArrival(sessionId)) return false;
  useWorkbenchUiStore.getState().setArtifactsOpen(sessionId, true);
  return true;
}

/**
 * The first time the IDE view shows for an arrived workspace in this visit:
 * the design report when nothing is open. Called by Workbench after arrival
 * when the view is IDE, and whenever the view becomes IDE. `ideShown` is keyed
 * by session id like `arrived`, so toggling Agent → IDE → Agent → IDE decides
 * once, and A → B → A decides again for A. (The Agent view's artifact panel
 * has its own home — the Runs/Files index — so it never needs this.)
 */
export function showIdeView(sessionId: string, ideShown: { current: string | null }): void {
  if (ideShown.current === sessionId) return;
  if (useStore.getState().currentSession?.id !== sessionId) return;
  ideShown.current = sessionId;
  openReportOnArrival(sessionId);
}
