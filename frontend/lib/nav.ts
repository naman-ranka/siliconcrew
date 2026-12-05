/**
 * URL contract for the workbench (S1) — the URL is the source of truth for
 * *where you are*:
 *
 *   /w/{sessionId}?chat={threadId}&view=agent|ide
 *
 * Session ids may contain `/` (project-scoped ids), so the /w route is a
 * catch-all segment and each path segment is percent-encoded individually —
 * the `/` structure survives as real URL segments.
 */

import { useWorkbenchUiStore } from "@/lib/workbenchUiStore";

export type ViewMode = "agent" | "ide";

/** The view a workspace opens in when nothing chose one — no `?view=` in the
 *  URL and no stored per-session shell preference. One workspace view by
 *  default: the Agent view; the IDE is one click away (top-bar toggle). */
export const DEFAULT_VIEW: ViewMode = "agent";

/** The view a `?view=` value names: "agent" or "ide" as written; anything
 *  else (absent, garbage) is the default view. */
export function viewFromParam(param: string | null | undefined): ViewMode {
  return param === "agent" || param === "ide" ? param : DEFAULT_VIEW;
}

export interface SessionUrlOpts {
  /** Thread id for the `?chat=` param. */
  chat?: string | null;
  /** Shell posture for the `?view=` param ("agent" | "ide", both real, S4). */
  view?: ViewMode | null;
}

/** Build the canonical `/w/…` URL for a session. */
export function sessionUrl(sessionId: string, opts?: SessionUrlOpts): string {
  const path = sessionId.split("/").map(encodeURIComponent).join("/");
  const q = new URLSearchParams();
  if (opts?.chat) q.set("chat", opts.chat);
  if (opts?.view) q.set("view", opts.view);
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
 * keeps the viewport still. Preserves a valid `?view=` if present. Shared by
 * ThreadSwitcher and Breadcrumb so the two stay consistent. */
export function replaceThreadUrl(
  router: RouterReplaceLike,
  sessionId: string,
  threadId: string | null
): void {
  if (typeof window === "undefined") return;
  if (!window.location.pathname.startsWith("/w/")) return;
  const view = new URLSearchParams(window.location.search).get("view");
  router.replace(
    sessionUrl(sessionId, {
      chat: threadId,
      view: view === "agent" || view === "ide" ? view : null,
    }),
    { scroll: false }
  );
}

/** Switch a workspace's view the one way every switcher does: remember it as
 *  the session's shell preference, then ROUTE to it (`?view=`, replace — not
 *  a history entry). The store follows the URL; never set the view directly.
 *  Used by the top-bar toggle and the Agent view's ⌘K. */
export function switchView(
  router: RouterReplaceLike,
  sessionId: string,
  view: ViewMode,
  chat: string | null
): void {
  useWorkbenchUiStore.getState().setShell(sessionId, view);
  router.replace(sessionUrl(sessionId, { chat, view }));
}
