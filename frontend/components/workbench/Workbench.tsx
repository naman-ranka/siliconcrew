"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  Panel,
  PanelGroup,
  PanelResizeHandle,
  type ImperativePanelHandle,
} from "react-resizable-panels";
import { X } from "lucide-react";
import { useStore } from "@/lib/store";
import { useAuth } from "@/lib/auth";
import { replaceThreadUrl, sessionUrl } from "@/lib/nav";
import { peekAuthIntent, takeAuthIntent } from "@/lib/authIntent";
import { useWorkbenchSync } from "@/lib/useWorkbenchSync";
import { useSessionUi, useWorkbenchUiStore } from "@/lib/workbenchUiStore";
import { useWorkbenchShortcuts } from "@/hooks/useWorkbenchShortcuts";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { ChatArea } from "@/components/chat/ChatArea";
import { SettingsModal } from "@/components/settings/SettingsModal";
import { TopBar } from "./TopBar";
import { FileExplorer } from "./FileExplorer";
import { FileContextMenu } from "./FileContextMenu";
import { ArtifactCenter } from "./ArtifactCenter";
import { DesignReportArtifact } from "./viewers/ReportArtifact";
import { BottomDock } from "./BottomDock";
import { RunsSection } from "./RunsPane";
import { CommandPalette } from "./CommandPalette";
import { CommandModal } from "./CommandModal";
import { CommandSurface } from "./CommandSurface";
import { QuickOpen } from "./QuickOpen";
import { QuickSwitch } from "./QuickSwitch";
import { Toaster } from "./Toaster";

/** Runs list's expanded share of the left column (%). */
const RUNS_DEFAULT_SIZE = 38;
/** The collapsed Runs section: its h-8 header row plus the 1px top border. */
const RUNS_HEADER_PX = 33;
/** Collapsed share before the column has been measured. */
const RUNS_HEADER_FALLBACK_PCT = 5;
/** The agent panel's first-open width (% of the row). */
const AGENT_DEFAULT_SIZE = 26;

export interface WorkbenchProps {
  /** Session id from the URL (`/w/[...sid]`) — the source of truth (S1). */
  sessionId: string;
  /** Thread id from the `?chat=` param, if any. */
  threadId?: string | null;
  /** The legacy `?view=` param, if present (two-posture era bookmarks).
   * There is one layout: "agent" opens the agent panel once; any value is
   * then dropped from the URL (router.replace). */
  legacyView?: string | null;
}

/**
 * SiliconCrew Workbench v2 — a pure layout shell.
 *
 * ONE layout. Top bar, then three columns: the file explorer over the Runs
 * list (left), the artifact center — pinned Results home tab — over the
 * Activity dock (center), and the agent panel (right, closed by default,
 * ⌘I). Every surface is prop-less and reads the stores itself; ephemeral
 * overlays (⌘K palette, param modal, quick-open, context menu) mount once at
 * the bottom and render from workbenchUiStore state.
 *
 * Selection is URL-driven (S1): the store follows the sessionId/threadId
 * props, never the other way — refresh, share, and back/forward just work.
 */
export function Workbench({ sessionId, threadId = null, legacyView = null }: WorkbenchProps) {
  const { currentSession, selectSessionById, selectThread, loadWorkbench, workspaceError } =
    useStore();
  const router = useRouter();
  const { status: authStatus, enabled: authEnabled, signIn } = useAuth();
  // The agent panel (right): closed by default, ⌘I / the top-bar "Agent"
  // button toggle it, a `?chat=` link opens it. Per-session, persisted.
  const { chatOpen, setChatOpen, runsCollapsed, setRunsCollapsed } = useSessionUi(currentSession?.id);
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

  // Keep the workbench fresh w.r.t. changes made by other clients (e.g. the
  // user's AI app via MCP): revalidate on focus + poll while a run is active.
  useWorkbenchSync();
  // The failure screen below mounts QuickSwitch and nothing else, so it gets
  // the "recovery" scope: ⌘O works there, and every other key falls through
  // to the browser (adversarial review — the full scope would have let a run
  // shortcut simulate the previously-loaded session from an error page).
  const showingFailure = loadFailure?.sessionId === sessionId;
  useWorkbenchShortcuts(showingFailure ? "recovery" : "workbench");

  // Runs panel: collapsed = exactly its header row. The group sizes panels in
  // percent, so the header's pixel height is converted from the measured
  // column height (until measured, a small fallback).
  const leftColumnRef = useRef<HTMLDivElement>(null);
  const runsPanelRef = useRef<ImperativePanelHandle>(null);
  const runsSizeRef = useRef(RUNS_DEFAULT_SIZE);
  const [leftColumnPx, setLeftColumnPx] = useState(0);
  useEffect(() => {
    const el = leftColumnRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver((entries) => {
      const h = entries[0]?.contentRect.height ?? 0;
      if (h > 0) setLeftColumnPx(h);
    });
    ro.observe(el);
    return () => ro.disconnect();
    // The column only exists while the layout (not the failure screen) shows.
  }, [showingFailure]);
  const runsHeaderPct =
    leftColumnPx > 0
      ? Math.min(30, Math.round((RUNS_HEADER_PX / leftColumnPx) * 100 * 100) / 100)
      : RUNS_HEADER_FALLBACK_PCT;
  const runsMinSize = Math.max(12, runsHeaderPct + 4);
  const prevRunsCollapsed = useRef(runsCollapsed);
  useEffect(() => {
    if (prevRunsCollapsed.current === runsCollapsed) return;
    prevRunsCollapsed.current = runsCollapsed;
    const panel = runsPanelRef.current;
    if (!panel) return;
    if (runsCollapsed) {
      if (!panel.isCollapsed()) panel.collapse();
    } else if (panel.isCollapsed()) {
      panel.resize(Math.max(runsSizeRef.current, runsMinSize));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runsCollapsed]);

  // Agent panel keep-alive: the layout follows `chatOpen` through the panel's
  // imperative handle; reopening restores the width the user last had.
  const agentPanelRef = useRef<ImperativePanelHandle>(null);
  const agentBodyRef = useRef<HTMLDivElement>(null);
  const agentSizeRef = useRef(AGENT_DEFAULT_SIZE);
  const prevChatOpen = useRef(chatOpen);
  useEffect(() => {
    // Act on CHANGES only: a (re)mounted panel already starts from
    // `defaultSize`, and its group has no layout yet on the mount pass.
    if (prevChatOpen.current === chatOpen) return;
    prevChatOpen.current = chatOpen;
    const panel = agentPanelRef.current;
    if (!panel) return;
    if (chatOpen) {
      if (panel.isCollapsed()) panel.resize(agentSizeRef.current);
      // Opening hands focus to the composer: ⌘I then typing must land in the
      // agent box, never in the RTL file the editor still held, and a stray
      // ⌥S must not launch a sim. Next frame: `inert` is lifted by the render
      // this effect follows, but focus() on a just-uninerted node can no-op.
      const raf = requestAnimationFrame(() => {
        const composer = agentBodyRef.current?.querySelector<HTMLTextAreaElement>("textarea");
        if (composer && !composer.disabled) composer.focus();
      });
      return () => cancelAnimationFrame(raf);
    }
    // Closing while the composer (or anything in the panel) has focus: hand
    // focus to the Agent toggle so keyboard input never lands in, or gets
    // stuck on, an inert subtree (⌘I fires from inside the composer).
    const body = agentBodyRef.current;
    const active = document.activeElement as HTMLElement | null;
    if (body && active && body.contains(active)) {
      const toggle = document.querySelector<HTMLElement>('[data-testid="topbar-agent"]');
      if (toggle) toggle.focus();
      else active.blur();
    }
    if (!panel.isCollapsed()) panel.collapse();
  }, [chatOpen]);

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
        if (!booted.current) await loadWorkbench();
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
      const ui = useWorkbenchUiStore.getState();
      ui.setLastSessionId(sessionId);
      // A link that names a chat (`?chat=`) or an old `?view=agent` bookmark
      // asks for the agent panel: open it. The legacy param is then dropped
      // (replace, not push) so the URL stays the one-layout contract.
      if (threadId || legacyView === "agent") ui.setChatOpen(sessionId, true);
      if (legacyView !== null && !cancelled) {
        router.replace(sessionUrl(sessionId, { chat: threadId }), { scroll: false });
      }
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
    })();

    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [authStatus, sessionId, threadId, legacyView, retryNonce]);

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

  // Workspace-load failure — surfaced so a transient or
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
          {/* Left — file explorer over the Runs list. ONE RunsSection mount
              (collapse/expand must not remount it: that would reset its kind
              filter and close an open Compare dialog). Collapsed, the runs
              panel shrinks to just its "Runs N" header — a size measured in
              pixels and expressed as the percentage the panel group needs —
              and the split handle is disabled. */}
          <Panel id="left" order={1} defaultSize={19} minSize={14} maxSize={26}>
            <div
              ref={leftColumnRef}
              className="flex h-full min-h-0 flex-col border-r border-border bg-surface-0"
            >
              <PanelGroup direction="vertical" className="min-h-0 flex-1">
                <Panel
                  id="explorer"
                  order={1}
                  defaultSize={100 - (runsCollapsed ? runsHeaderPct : RUNS_DEFAULT_SIZE)}
                  minSize={20}
                >
                  <FileExplorer />
                </Panel>
                <PanelResizeHandle
                  disabled={runsCollapsed}
                  tabIndex={runsCollapsed ? -1 : 0}
                  className={cn(
                    "transition-colors",
                    // Zero-height while collapsed: the header % is of the full column.
                    runsCollapsed ? "h-0 pointer-events-none" : "h-1 bg-border hover:bg-primary"
                  )}
                />
                <Panel
                  id="runs"
                  order={2}
                  ref={runsPanelRef}
                  collapsible
                  collapsedSize={runsHeaderPct}
                  defaultSize={runsCollapsed ? runsHeaderPct : RUNS_DEFAULT_SIZE}
                  minSize={runsMinSize}
                  onResize={(size) => {
                    if (size > runsHeaderPct + 0.5) runsSizeRef.current = size;
                  }}
                  onCollapse={() => {
                    // Dragged shut: the store follows the layout.
                    if (!runsCollapsed) setRunsCollapsed(true);
                  }}
                >
                  <RunsSection />
                </Panel>
              </PanelGroup>
            </div>
          </Panel>

          <PanelResizeHandle className="w-1 bg-border hover:bg-primary transition-colors" />

          {/* Center — artifact center (Results home) over the Activity dock */}
          {/* No defaultSize: the center takes what the side panels leave. */}
          <Panel id="center" order={2} minSize={30}>
            <div className="flex h-full min-h-0 flex-col">
              <div className="flex-1 min-h-0">
                <ArtifactCenter homeSlot={<DesignReportArtifact />} homeLabel="Results" />
              </div>
              <BottomDock />
            </div>
          </Panel>

          {/* Right — the agent panel (ChatArea brings its own header).
              KEEP-ALIVE: always mounted; closed = collapsed to width 0 and
              `inert` (untabbable, unclickable, hidden from AT), so ⌘I or the X
              never throws away an unsent draft or the scroll position. The
              group needs a handle between every pair of panels, so the handle
              stays too: zero-width, disabled and untabbable while closed. */}
          <PanelResizeHandle
            disabled={!chatOpen}
            tabIndex={chatOpen ? 0 : -1}
            aria-hidden={chatOpen ? undefined : true}
            className={
              chatOpen ? "w-1 bg-border hover:bg-primary transition-colors" : "w-0 pointer-events-none"
            }
          />
          <Panel
            id="agent"
            order={3}
            ref={agentPanelRef}
            collapsible
            collapsedSize={0}
            defaultSize={chatOpen ? AGENT_DEFAULT_SIZE : 0}
            minSize={20}
            maxSize={36}
            onResize={(size) => {
              if (size > 0) agentSizeRef.current = size;
            }}
            onCollapse={() => {
              // Dragged shut: the store follows the layout, same as the X.
              if (chatOpen) setChatOpen(false);
            }}
          >
            <div
              // The border only while open: a 1px border would give the
              // collapsed panel a 1px sliver (and a non-empty box).
              className={cn("flex h-full min-h-0 flex-col", chatOpen && "border-l border-border")}
              data-testid="agent-panel"
              data-state={chatOpen ? "open" : "closed"}
              aria-hidden={chatOpen ? undefined : true}
              // React 18 drops a boolean `inert`; the empty string sets the
              // attribute (the types say boolean, hence the cast).
              {...((chatOpen ? {} : { inert: "" }) as Record<string, unknown>)}
              ref={agentBodyRef}
            >
              <div className="flex h-7 shrink-0 items-center gap-2 border-b border-border bg-surface-1 pl-3 pr-1">
                <span className="text-xs font-medium">Agent</span>
                <Button
                  variant="ghost"
                  size="icon"
                  className="ml-auto h-6 w-6"
                  title="Close agent (⌘I)"
                  aria-label="Close agent"
                  onClick={() => setChatOpen(false)}
                >
                  <X className="h-3.5 w-3.5" />
                </Button>
              </div>
              <div className="flex-1 min-h-0">
                <ChatArea />
              </div>
            </div>
          </Panel>
        </PanelGroup>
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
