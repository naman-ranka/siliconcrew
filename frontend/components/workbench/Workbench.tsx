"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Panel, PanelGroup, PanelResizeHandle } from "react-resizable-panels";
import { PanelRightClose, PanelRightOpen } from "lucide-react";
import { sessionLoadInFlight, useStore } from "@/lib/store";
import { useAuth } from "@/lib/auth";
import { DEFAULT_VIEW, replaceThreadUrl } from "@/lib/nav";
import { peekAuthIntent, takeAuthIntent } from "@/lib/authIntent";
import { useWorkbenchSync } from "@/lib/useWorkbenchSync";
import { useSessionUi, useWorkbenchUiStore } from "@/lib/workbenchUiStore";
import { useWorkbenchShortcuts } from "@/hooks/useWorkbenchShortcuts";
import { arriveAtWorkspace, showIdeView } from "@/lib/workspaceArrival";
import { Button } from "@/components/ui/button";
import { ChatArea } from "@/components/chat/ChatArea";
import { SettingsModal } from "@/components/settings/SettingsModal";
import { AgentShell } from "./AgentShell";
import { TopBar } from "./TopBar";
import { FileExplorer } from "./FileExplorer";
import { FileContextMenu } from "./FileContextMenu";
import { ArtifactCenter } from "./ArtifactCenter";
import { BottomDock } from "./BottomDock";
import { CommandPalette } from "./CommandPalette";
import { CommandModal } from "./CommandModal";
import { CommandSurface } from "./CommandSurface";
import { QuickOpen } from "./QuickOpen";
import { QuickSwitch } from "./QuickSwitch";
import { Toaster } from "./Toaster";

export interface WorkbenchProps {
  /** Session id from the URL (`/w/[...sid]`) — the source of truth (S1). */
  sessionId: string;
  /** Thread id from the `?chat=` param, if any. */
  threadId?: string | null;
  /** `?view=` posture (S4): "agent" mounts the prompt+view AgentShell,
   * "ide" the full IDE layout. Same stores either way. Default: DEFAULT_VIEW. */
  view?: "agent" | "ide";
}

/**
 * SiliconCrew Workbench v2 — a pure layout shell.
 *
 * Top bar, then three columns: the file explorer (left), the artifact center
 * over the Activity/Runs dock (center), and the collapsible assistant rail
 * (right). Every surface is prop-less and reads the stores itself; ephemeral
 * overlays (⌘K palette, param modal, quick-open, context menu) mount once at
 * the bottom and render from workbenchUiStore state.
 *
 * Selection is URL-driven (S1): the store follows the sessionId/threadId
 * props, never the other way — refresh, share, and back/forward just work.
 */
export function Workbench({ sessionId, threadId = null, view = DEFAULT_VIEW }: WorkbenchProps) {
  const { currentSession, selectSessionById, selectThread, loadWorkbench, workspaceError } =
    useStore();
  const router = useRouter();
  const { status: authStatus, enabled: authEnabled, signIn } = useAuth();
  // The assistant rail is collapsible (per-session, persisted) so the artifact
  // center gets full width when the user is driving the pipeline themselves.
  const { chatOpen, setChatOpen } = useSessionUi(currentSession?.id);
  // Honest failure for a dead deep link — never an empty-looking workbench,
  // and never "not found" for a backend that simply did not answer (#93).
  // Carries the id it is about: the QuickSwitch mounted on the failure screen
  // changes `sessionId` without remounting Workbench, and a failure left over
  // from the old id would accuse the healthy session the user just picked
  // ("Session healthy-block was not found") for the whole of its load.
  const [loadFailure, setLoadFailure] = useState<{
    sessionId: string;
    reason: "not_found" | "unreachable";
    message: string;
  } | null>(null);
  // Bumped by the failure screen's Retry — re-runs the whole load effect
  // (session → threads → ?chat= sync), not just the session fetch.
  const [retryNonce, setRetryNonce] = useState(0);
  const [retrying, setRetrying] = useState(false);
  // One workbench refresh per mount when the session was already selected
  // (client-side remount); thread-only URL changes must not re-hydrate.
  const booted = useRef(false);
  // The session the arrival rules (first prompt, report-on-open) last ran
  // for — keyed by id, see arriveAtWorkspace.
  const arrivedFor = useRef<string | null>(null);
  // The session whose IDE view has shown this visit (report-on-open decided).
  const ideShownFor = useRef<string | null>(null);
  // The view as of now — the load effect is async and must not act on the
  // view it started under if the user toggled meanwhile.
  const viewRef = useRef(view);
  viewRef.current = view;

  // Keep the workbench fresh w.r.t. changes made by other clients (e.g. the
  // user's AI app via MCP): revalidate on focus + poll while a run is active.
  useWorkbenchSync();
  // Agent posture claims only ⌘P/⌘O (viewing) and ⌘K (switch to the IDE,
  // palette open); the IDE gets the full set — ⌘L/⌘R/⌘Y/⌘E/⌘J must NOT fire
  // in the agent shell (revision 3).
  // The failure screen below mounts QuickSwitch and nothing else, so it gets
  // the "recovery" scope: ⌘O works there, and every other key falls through
  // to the browser (adversarial review — the IDE scope would have let ⌘R run
  // a simulation on the previously-loaded session from an error page).
  const showingFailure = loadFailure?.sessionId === sessionId;
  useWorkbenchShortcuts(showingFailure ? "recovery" : view === "agent" ? "agent" : "ide", true, router);

  // Store follows the URL: session + thread from props, re-run on back/forward
  // (prop changes). Compares before dispatching so URL-sync writes from the
  // ThreadSwitcher (router.replace) never loop. Auth-wait stays: never fetch
  // before the token is restored.
  useEffect(() => {
    if (authStatus === "loading" || !sessionId) return;
    let cancelled = false;

    void (async () => {
      if (useStore.getState().currentSession?.id === sessionId) {
        // Same session (remount or thread-only change) → refresh once per mount.
        // If selectSession is still opening it (an overlapping effect run),
        // wait for that load instead of starting a second hydration.
        if (!booted.current) await (sessionLoadInFlight(sessionId) ?? loadWorkbench());
        if (!cancelled) setLoadFailure(null);
      } else {
        const res = await selectSessionById(sessionId);
        if (cancelled) return;
        setLoadFailure(res.ok ? null : { sessionId, reason: res.reason, message: res.message });
        if (!res.ok) {
          setRetrying(false);
          // P2-3: the Surface's auth-intent replay host never fires here (no
          // currentSession), and the Launcher routes to the intent's session
          // on every visit to `/` while it is stashed. A signed-in "not found"
          // is final for that id — consume the intent so the dead link is
          // visited once, not looped. "unreachable" keeps it (Retry may open
          // the session); the signed-out screen keeps it too (its own sign-in
          // re-runs this load with the intent's rightful owner).
          const intent = peekAuthIntent("surfaceCommand");
          if (
            res.reason === "not_found" &&
            !(authEnabled && authStatus === "anonymous") &&
            intent?.kind === "surfaceCommand" &&
            intent.sessionId === sessionId
          ) {
            takeAuthIntent("surfaceCommand");
          }
          return;
        }
      }
      booted.current = true;
      if (!cancelled) setRetrying(false);
      useWorkbenchUiStore.getState().setLastSessionId(sessionId);
      // Thread follows the ?chat= param (compare first) — VALIDATED against
      // the loaded list: a stale/crafted id must not be selected (the WS
      // would reject it anyway; F2). Before declaring an id unknown, refresh
      // the list ONCE — on same-session navigations the local list can be
      // stale (a thread created by another client). Unknown id → default
      // thread + clean URL, and only when the list truly loaded — a failed
      // load must not eat a valid id.
      if (threadId && threadId !== useStore.getState().activeThreadId) {
        const known = () => useStore.getState().threads.some((t) => t.id === threadId);
        if (!known()) {
          await useStore.getState().loadThreads();
          if (cancelled) return;
        }
        const { threadsLoading, chatError } = useStore.getState();
        if (known()) {
          await selectThread(threadId);
        } else if (!threadsLoading && !chatError) {
          replaceThreadUrl(router, sessionId, useStore.getState().activeThreadId);
        }
      }
      if (cancelled) return;
      // Once per arrival: the launcher's first prompt, and (IDE) the design
      // report when nothing is open (lib/workspaceArrival).
      if (arriveAtWorkspace(sessionId, arrivedFor, viewRef.current) && viewRef.current === "ide") {
        showIdeView(sessionId, ideShownFor);
      }
    })();

    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [authStatus, sessionId, threadId, retryNonce]);

  // Arrival is the Agent view by default: the first switch to the IDE in this
  // visit gets the same report-on-open rule an IDE arrival does. Only once the
  // workspace has arrived (loaded) — before that the load effect decides.
  useEffect(() => {
    if (view === "ide" && arrivedFor.current === sessionId) showIdeView(sessionId, ideShownFor);
  }, [view, sessionId]);

  // Only ever shown for the id it was recorded against (see the state decl).
  if (loadFailure && loadFailure.sessionId === sessionId) {
    // ONE screen for every way a deep link can fail to open, with the verdict
    // in the headline — the reason is honest, the layout is not duplicated.
    // All of them mount QuickSwitch + Toaster so ⌘O still works: a dead deep
    // link must not be a trap with no way out but the URL bar (#93 Bug 5).
    //
    // Blind-test finding S5: for a signed-out visitor, tenancy hides every
    // session — "not found" would tell a returning user (expired/failed token
    // refresh) that their work is GONE. Say the true cause and offer the fix;
    // when sign-in completes, the load effect re-runs (authStatus is a dep)
    // and the workspace opens without a manual reload.
    const signedOut = authEnabled && authStatus === "anonymous";
    const screen = signedOut
      ? { testId: "workbench-signin-required", title: `Sign in to open ${sessionId}.` }
      : loadFailure.reason === "unreachable"
        ? {
            testId: "workbench-unreachable",
            // "not found" here would be a lie: the session may be perfectly
            // alive and only the server unreachable.
            title: `Couldn't reach the server to open ${sessionId}.`,
            detail: `${loadFailure.message} — the session may still be there.`,
          }
        : { testId: "workbench-not-found", title: `Session ${sessionId} was not found.` };

    return (
      <main
        data-testid={screen.testId}
        className="flex h-screen w-screen flex-col items-center justify-center gap-3 bg-surface-0"
      >
        <p className="text-sm text-muted-foreground">{screen.title}</p>
        {screen.detail && (
          <p className="max-w-md px-6 text-center text-xs text-muted-foreground/80">
            {screen.detail}
          </p>
        )}

        {signedOut ? (
          <Button size="sm" onClick={() => void signIn()}>
            Sign in
          </Button>
        ) : (
          // Retry is offered for a 404 too: a fresh deep link can lose a race
          // with the instance that created the session, and one GET is cheap.
          <Button
            size="sm"
            variant="outline"
            disabled={retrying}
            onClick={() => {
              setRetrying(true);
              setRetryNonce((n) => n + 1);
            }}
          >
            {retrying ? "Retrying…" : "Retry"}
          </Button>
        )}

        <button
          type="button"
          onClick={() => useWorkbenchUiStore.getState().setQuickSwitchOpen(true)}
          className="text-sm text-primary hover:underline"
        >
          Open another session (⌘O)
        </button>
        <Link href="/" className="text-sm text-primary hover:underline">
          Back to home
        </Link>
        <QuickSwitch />
        <Toaster />
      </main>
    );
  }

  // Workspace-load failure — surfaced (in BOTH shells) so a transient or
  // unavailable workspace never silently reads as an empty new session.
  const workspaceErrorBanner = workspaceError ? (
    <div
      role="alert"
      className="flex items-center gap-2 px-3 py-1.5 text-xs border-b border-status-fail/30 bg-status-fail/10 text-status-fail"
    >
      <span className="flex-1 truncate">{workspaceError}</span>
      <Button
        variant="ghost"
        size="sm"
        className="h-6 px-2 text-xs text-status-fail hover:bg-status-fail/15"
        onClick={() => void loadWorkbench()}
      >
        Retry
      </Button>
    </div>
  ) : null;

  if (view === "agent") {
    // Agent-first shell (S4/Wave 8) — prompt + view ONLY (revision 3):
    // QuickOpen (⌘P, viewing) stays; ⌘O opens the shell's own NavRail (the
    // rail replaces the QuickSwitch modal in this posture). CommandPalette,
    // CommandModal, CommandSurface and the file context menu do NOT mount.
    return (
      <main
        data-testid="workbench-agent"
        className="h-screen w-screen overflow-hidden flex flex-col bg-surface-0"
      >
        {workspaceErrorBanner}
        <AgentShell />

        {/* Shared overlays only — no command invocation surfaces. */}
        <QuickOpen />
        <Toaster />
        <SettingsModal />
      </main>
    );
  }

  return (
    <main
      data-testid="workbench-v2"
      className="h-screen w-screen overflow-hidden flex flex-col bg-surface-0"
    >
      <TopBar />

      {workspaceErrorBanner}

      {/* Content row */}
      <div className="flex flex-1 min-h-0">
        <PanelGroup direction="horizontal" className="flex-1 min-w-0">
          {/* Left — file explorer */}
          <Panel defaultSize={19} minSize={14} maxSize={26}>
            <div className="flex h-full min-h-0 flex-col border-r border-border bg-surface-0">
              <FileExplorer />
            </div>
          </Panel>

          <PanelResizeHandle className="w-1 bg-border hover:bg-primary transition-colors" />

          {/* Center — artifact center over the Activity/Runs dock */}
          <Panel defaultSize={55} minSize={30}>
            <div className="flex h-full min-h-0 flex-col">
              <div className="flex-1 min-h-0">
                <ArtifactCenter />
              </div>
              <BottomDock />
            </div>
          </Panel>

          {/* Right — assistant rail (ChatArea brings its own header). */}
          {chatOpen && (
            <>
              <PanelResizeHandle className="w-1 bg-border hover:bg-primary transition-colors" />
              <Panel defaultSize={26} minSize={20} maxSize={36}>
                <div className="flex h-full min-h-0 flex-col border-l border-border">
                  {/* Slim rail strip: just the collapse control (ChatArea's own
                      header already shows session name + thread switcher). */}
                  <div className="flex h-7 shrink-0 items-center justify-end border-b border-border bg-surface-1 px-1">
                    <Button
                      variant="ghost"
                      size="icon"
                      className="h-6 w-6"
                      title="Collapse assistant"
                      aria-label="Collapse assistant"
                      onClick={() => setChatOpen(false)}
                    >
                      <PanelRightClose className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                  <div className="flex-1 min-h-0">
                    <ChatArea />
                  </div>
                </div>
              </Panel>
            </>
          )}
        </PanelGroup>

        {/* Collapsed rail — a slim vertical strip that reopens the assistant. */}
        {!chatOpen && (
          <button
            type="button"
            onClick={() => setChatOpen(true)}
            title="Open assistant"
            aria-label="Open assistant"
            data-testid="assistant-rail-open"
            className="flex w-9 shrink-0 flex-col items-center gap-2 border-l border-border bg-surface-1 pt-3 text-muted-foreground outline-none transition-colors hover:bg-surface-2 hover:text-primary focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-primary/60"
          >
            <PanelRightOpen className="h-4 w-4" />
            <span className="text-[10px] uppercase tracking-wide [writing-mode:vertical-rl]">
              Assistant
            </span>
          </button>
        )}
      </div>

      {/* Global overlays — mounted once, driven by workbenchUiStore state. */}
      <CommandPalette />
      <CommandModal />
      <CommandSurface />
      <QuickOpen />
      <QuickSwitch />
      <FileContextMenu />
      <Toaster />
      <SettingsModal />
    </main>
  );
}
