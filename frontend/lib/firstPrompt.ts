// Prompt-first start (launcher composer → new workspace → first message).
//
// The launcher creates the workspace, parks the prompt HERE keyed by the new
// session id, and routes to /w/{id}?view=agent. The workbench takes it once
// its normal load has finished (session selected, threads + history loaded)
// and sends it through the ordinary sendMessage path — the same send the
// composer uses, so the transcript, event log and model are all the normal
// ones. In-memory on purpose: the hand-off is one client-side navigation; a
// hard reload in between simply drops it (the workspace exists, the user
// retypes), which is better than a stale prompt firing on some later visit.

let pending: { sessionId: string; prompt: string } | null = null;

export function setPendingFirstPrompt(sessionId: string, prompt: string): void {
  pending = { sessionId, prompt };
}

/** Read-and-clear, only for the session it was parked for. */
export function takePendingFirstPrompt(sessionId: string): string | null {
  if (!pending || pending.sessionId !== sessionId) return null;
  const { prompt } = pending;
  pending = null;
  return prompt;
}

export function clearPendingFirstPrompt(): void {
  pending = null;
}
