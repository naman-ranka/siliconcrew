// What happens once when you arrive in a workspace.

import { useStore } from "@/lib/store";
import { takePendingFirstPrompt } from "@/lib/firstPrompt";

/**
 * Everything that happens ONCE when a workspace has finished loading, called
 * by the Workbench load effect. `arrived` is the caller's per-mount record of
 * the session it last decided for: Workbench stays mounted across
 * /w/A → /w/B, so it is keyed by id — B is a new arrival, while a thread-only
 * URL change or a refresh is not.
 */
export function arriveAtWorkspace(
  sessionId: string,
  _view: "agent" | "ide",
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
}
