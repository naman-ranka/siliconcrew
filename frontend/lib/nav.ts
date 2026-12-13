/**
 * URL contract for the workbench (S1) — the URL is the source of truth for
 * *where you are*:
 *
 *   /w/{sessionId}?chat={threadId}
 *
 * There is ONE workspace layout. The legacy `?view=agent` (old bookmarks from
 * the two-posture era) is still parsed by the /w page: it opens the agent
 * panel once and the param is dropped from the URL. New URLs never carry it.
 *
 * Session ids may contain `/` (project-scoped ids), so the /w route is a
 * catch-all segment and each path segment is percent-encoded individually —
 * the `/` structure survives as real URL segments.
 */

/** Legacy posture value — parsed only for compatibility (old `?view=agent`
 *  links, stashed sign-in intents); there is one layout now. */
export type ViewMode = "agent" | "ide";

export interface SessionUrlOpts {
  /** Thread id for the `?chat=` param (opens the agent panel on that chat). */
  chat?: string | null;
}

/** Build the canonical `/w/…` URL for a session. */
export function sessionUrl(sessionId: string, opts?: SessionUrlOpts): string {
  const path = sessionId.split("/").map(encodeURIComponent).join("/");
  const q = new URLSearchParams();
  if (opts?.chat) q.set("chat", opts.chat);
  const qs = q.toString();
  return `/w/${path}${qs ? `?${qs}` : ""}`;
}

/** Structural subset of Next's app router — keeps this lib testable. */
export interface RouterLike {
  push: (href: string) => void;
}

/** Navigate to a session — switching sessions ROUTES (the /w page effect then
 * drives store selection from the URL); callers must not selectSession directly. */
export function openSession(router: RouterLike, sessionId: string, opts?: SessionUrlOpts): void {
  router.push(sessionUrl(sessionId, opts));
}

/** Structural subset of the router's replace() — see RouterLike. */
export interface RouterReplaceLike {
  replace: (href: string, opts?: { scroll?: boolean }) => void;
}

/** Mirror the active thread into the URL's `?chat=` so refresh keeps the
 * conversation — but only on /w/ routes; the Launcher has no session URL to
 * sync. replace (not push): thread hops aren't history entries; scroll:false
 * keeps the viewport still. Never carries the legacy `?view=`. Shared by
 * ThreadSwitcher and the Workbench so the two stay consistent. */
export function replaceThreadUrl(
  router: RouterReplaceLike,
  sessionId: string,
  threadId: string | null
): void {
  if (typeof window === "undefined") return;
  if (!window.location.pathname.startsWith("/w/")) return;
  router.replace(sessionUrl(sessionId, { chat: threadId }), { scroll: false });
}
