import { useMemo } from "react";
import { create } from "zustand";
import { persist, createJSONStorage } from "zustand/middleware";

// Workbench v2 UI-chrome store — SEPARATE from the data store (lib/store.ts) so
// pure view state (open tabs, dock layout, expanded dirs) survives reloads via
// localStorage without ever persisting data-layer caches. Only `perSession`,
// `lastSessionId` and `showInternalFiles` are persisted (partialize);
// everything else is ephemeral per page load.

export interface SessionUiState {
  // Artifact keys (lib/artifactKeys.ts) open in the center tab strip.
  openTabs: string[];
  activeTab: string | null;
  unreadRunIds: string[];
  expandedDirs: string[];
  dockTab?: "activity" | "runs";
  /** The bottom dock (Activity) is collapsed to its header bar. */
  dockCollapsed: boolean;
  /** The Runs list (left column, under the Explorer) is collapsed to its
   *  header. Optional-field pattern: absent = expanded. */
  runsCollapsed?: boolean;
  /** The agent panel (right). Closed by default; ⌘I toggles. */
  chatOpen: boolean;
}

// Pre-VCD-viewer tabs opened a `.vcd` as `code:<path>` (Monaco). VCDs now
// belong to the waveform viewer via `wavefile:<path>`. A stale `code:*.vcd`
// key would render the same dump in BOTH Monaco and the waveform viewer — remap
// it on rehydration (see the persist `migrate` below).
function migrateVcdTabKey(key: string): string {
  if (key.startsWith("code:") && key.slice(5).toLowerCase().endsWith(".vcd")) {
    return `wavefile:${key.slice(5)}`;
  }
  return key;
}

/** The design report used to open as its own `report` tab; it is now the
 *  pinned Results home tab (activeTab === null), so the key never lives in
 *  openTabs. */
export const RESULTS_KEY = "report";

/** persist migrations, chained (never throws: a throwing migrate makes
 * persist drop all saved tabs, so every shape is guarded):
 *   v1 → v2: remap stale `code:*.vcd` tab keys to `wavefile:*`.
 *   v2 → v3 (one layout): drop the posture fields (`shell`, `artifactsOpen`,
 *     `artifactsWide`) and `dockTab`; strip the `report` key from openTabs
 *     (Results is the home tab now); reset every session's `chatOpen` to
 *     false so the new closed-by-default agent panel applies once to all.
 * Exported for direct testing. */
export function migrateWorkbenchUi(persisted: unknown, version: number): unknown {
  const state = persisted as { perSession?: Record<string, unknown> } | null;
  if (!state || version >= 3 || !state.perSession || typeof state.perSession !== "object") {
    return state;
  }
  const perSession: Record<string, unknown> = {};
  for (const [sid, raw] of Object.entries(state.perSession)) {
    if (!raw || typeof raw !== "object") {
      perSession[sid] = raw;
      continue;
    }
    const ui = { ...(raw as Record<string, unknown>) };
    for (const gone of ["shell", "artifactsOpen", "artifactsWide", "dockTab"]) delete ui[gone];
    let openTabs = Array.isArray(ui.openTabs) ? (ui.openTabs as string[]) : null;
    let activeTab = (ui.activeTab ?? null) as string | null;
    if (openTabs && version < 2) {
      const seen = new Set<string>();
      openTabs = openTabs
        .map(migrateVcdTabKey)
        .filter((k) => (seen.has(k) ? false : (seen.add(k), true)));
      activeTab = activeTab ? migrateVcdTabKey(activeTab) : activeTab;
    }
    if (openTabs) openTabs = openTabs.filter((k) => k !== RESULTS_KEY);
    if (activeTab === RESULTS_KEY) activeTab = null;
    perSession[sid] = {
      ...ui,
      ...(openTabs ? { openTabs } : {}),
      activeTab,
      chatOpen: false,
    };
  }
  return { ...state, perSession };
}

export function emptySessionUi(): SessionUiState {
  return {
    openTabs: [],
    activeTab: null,
    unreadRunIds: [],
    expandedDirs: [],
    dockCollapsed: false,
    // One layout: the agent is a right panel, closed until ⌘I / the top-bar
    // button / a `?chat=` link opens it.
    chatOpen: false,
  };
}

export interface ContextMenuState {
  x: number;
  y: number;
  path: string;
  /** Row kind — dir rows get the (smaller) folder menu. Default: "file". */
  kind?: "file" | "dir" | "empty";
}

interface WorkbenchUiState {
  // Persisted (partialize): per-session UI chrome, keyed by session id.
  perSession: Record<string, SessionUiState>;
  // Persisted (partialize): last session opened at /w/{id} — set by the /w
  // page when a session loads successfully; the legacy /workbench shim
  // redirects here (S1).
  lastSessionId: string | null;
  // Persisted (partialize), global — a preference about the explorer, not
  // about one workspace: show the platform's internal files
  // (lib/fileTree.ts INTERNAL_FILES) in the tree.
  showInternalFiles: boolean;

  // Ephemeral (never persisted).
  paletteOpen: boolean;
  quickOpenOpen: boolean;
  /** ⌘O session quick-switch overlay (S3). */
  quickSwitchOpen: boolean;
  commandModal: string | null;
  commandSurfaceOpen: boolean;
  // Tab key to flash (attention pulse) — set by openTab, cleared by clearFlash.
  flashKey: string | null;
  contextMenu: ContextMenuState | null;
  // FileExplorer "New file" inline input: null = closed; "" = root; a dir
  // path pre-fills the input with `<dir>/`.
  newFilePrefix: string | null;
  /** What the inline creator makes: a file, or a folder (via its .gitkeep). */
  newFileKind: "file" | "folder";
  /** Set to a workspace-relative dir ("" = root) to ask the FileExplorer to
   *  open its file picker for THAT directory; it clears the slot once opened.
   *  A request slot rather than shared state — the picker is a one-shot
   *  gesture, and the hidden input lives with the explorer that owns it. */
  uploadRequestDir: string | null;

  // Actions
  openTab: (sessionId: string, key: string) => void;
  closeTab: (sessionId: string, key: string) => void;
  setActiveTab: (sessionId: string, key: string | null) => void;
  markUnread: (sessionId: string, runId: string) => void;
  clearUnread: (sessionId: string, runId: string) => void;
  toggleDir: (sessionId: string, path: string) => void;
  setDockTab: (sessionId: string, tab: "activity" | "runs") => void;
  setDockCollapsed: (sessionId: string, collapsed: boolean) => void;
  setRunsCollapsed: (sessionId: string, collapsed: boolean) => void;
  /** Expand the Runs list (left column) — the one way any surface "goes to
   *  the runs" (palette, live pill, Command Surface). */
  revealRuns: (sessionId: string) => void;
  /** Expand the Activity dock — the one way any surface "goes to activity". */
  revealActivity: (sessionId: string) => void;
  setChatOpen: (sessionId: string, open: boolean) => void;
  setShowInternalFiles: (show: boolean) => void;
  setLastSessionId: (sessionId: string | null) => void;
  setPaletteOpen: (open: boolean) => void;
  setQuickOpenOpen: (open: boolean) => void;
  setQuickSwitchOpen: (open: boolean) => void;
  setCommandModal: (id: string | null) => void;
  setCommandSurfaceOpen: (open: boolean) => void;
  setContextMenu: (menu: ContextMenuState | null) => void;
  setNewFilePrefix: (prefix: string | null, kind?: "file" | "folder") => void;
  requestUpload: (dir: string | null) => void;
  clearFlash: () => void;
}

export const useWorkbenchUiStore = create<WorkbenchUiState>()(
  persist(
    (set) => {
      // Update one session's UI slice, defaulting missing sessions.
      const updateSession = (
        sessionId: string,
        fn: (ui: SessionUiState) => SessionUiState
      ) =>
        set((s) => ({
          perSession: {
            ...s.perSession,
            [sessionId]: fn(s.perSession[sessionId] ?? emptySessionUi()),
          },
        }));

      return {
        perSession: {},
        lastSessionId: null,
        showInternalFiles: false,

        paletteOpen: false,
        commandSurfaceOpen: false,
        quickOpenOpen: false,
        quickSwitchOpen: false,
        commandModal: null,
        flashKey: null,
        contextMenu: null,
        newFilePrefix: null,
        newFileKind: "file",
        uploadRequestDir: null,

        openTab: (sessionId, key) => {
          // The design report IS the pinned Results home tab: opening it
          // focuses home (activeTab null) instead of a duplicate tab, and the
          // attention flash targets home (ArtifactCenter reads RESULTS_KEY).
          if (key === RESULTS_KEY) {
            updateSession(sessionId, (ui) => ({ ...ui, activeTab: null }));
            set({ flashKey: RESULTS_KEY });
            return;
          }
          updateSession(sessionId, (ui) => ({
            ...ui,
            // Focus if already open, else append.
            openTabs: ui.openTabs.includes(key) ? ui.openTabs : [...ui.openTabs, key],
            activeTab: key,
          }));
          set({ flashKey: key });
        },

        closeTab: (sessionId, key) => {
          updateSession(sessionId, (ui) => {
            const openTabs = ui.openTabs.filter((k) => k !== key);
            return {
              ...ui,
              openTabs,
              // Closing the active tab falls back to the last remaining tab.
              activeTab:
                ui.activeTab === key
                  ? openTabs[openTabs.length - 1] ?? null
                  : ui.activeTab,
            };
          });
        },

        setActiveTab: (sessionId, key) => {
          updateSession(sessionId, (ui) => ({ ...ui, activeTab: key }));
        },

        markUnread: (sessionId, runId) => {
          updateSession(sessionId, (ui) => ({
            ...ui,
            unreadRunIds: ui.unreadRunIds.includes(runId)
              ? ui.unreadRunIds
              : [...ui.unreadRunIds, runId],
          }));
        },

        clearUnread: (sessionId, runId) => {
          updateSession(sessionId, (ui) => ({
            ...ui,
            unreadRunIds: ui.unreadRunIds.filter((id) => id !== runId),
          }));
        },

        toggleDir: (sessionId, path) => {
          updateSession(sessionId, (ui) => ({
            ...ui,
            expandedDirs: ui.expandedDirs.includes(path)
              ? ui.expandedDirs.filter((p) => p !== path)
              : [...ui.expandedDirs, path],
          }));
        },

        setDockTab: (sessionId, tab) => {
          updateSession(sessionId, (ui) => ({ ...ui, dockTab: tab }));
        },

        setDockCollapsed: (sessionId, collapsed) => {
          updateSession(sessionId, (ui) => ({ ...ui, dockCollapsed: collapsed }));
        },

        setRunsCollapsed: (sessionId, collapsed) => {
          updateSession(sessionId, (ui) => ({ ...ui, runsCollapsed: collapsed }));
        },

        revealRuns: (sessionId) => {
          updateSession(sessionId, (ui) => ({ ...ui, runsCollapsed: false }));
        },

        revealActivity: (sessionId) => {
          updateSession(sessionId, (ui) => ({ ...ui, dockCollapsed: false }));
        },

        setChatOpen: (sessionId, open) => {
          updateSession(sessionId, (ui) => ({ ...ui, chatOpen: open }));
        },

        setShowInternalFiles: (show) => set({ showInternalFiles: show }),

        setLastSessionId: (sessionId) => set({ lastSessionId: sessionId }),

        setPaletteOpen: (open) => set({ paletteOpen: open }),
        setCommandSurfaceOpen: (open) => set({ commandSurfaceOpen: open }),
        setQuickOpenOpen: (open) => set({ quickOpenOpen: open }),
        setQuickSwitchOpen: (open) => set({ quickSwitchOpen: open }),
        setCommandModal: (id) => set({ commandModal: id }),
        setContextMenu: (menu) => set({ contextMenu: menu }),
        setNewFilePrefix: (prefix, kind) =>
          set({ newFilePrefix: prefix, newFileKind: prefix == null ? "file" : kind ?? "file" }),
        requestUpload: (dir) => set({ uploadRequestDir: dir }),
        clearFlash: () => set({ flashKey: null }),
      };
    },
    {
      name: "sc-workbench-ui",
      version: 3,
      // v1 → v2 (.vcd tab keys) → v3 (one layout); see migrateWorkbenchUi.
      migrate: migrateWorkbenchUi,
      // SSR-safe: on the server `localStorage` doesn't exist — createJSONStorage
      // catches the getter throwing and persist quietly skips hydration.
      storage: createJSONStorage(() => localStorage),
      // Persist ONLY the per-session chrome, the last-opened session id and
      // the explorer's internal-files preference; palette/menus/flash are
      // ephemeral.
      partialize: (s) => ({
        perSession: s.perSession,
        lastSessionId: s.lastSessionId,
        showInternalFiles: s.showInternalFiles,
      }),
    }
  )
);

// Bound per-session view: the session's UI state (or defaults) plus actions
// pre-bound to that session id. Safe with a null session (no-op actions).
export function useSessionUi(sessionId: string | null | undefined) {
  const session = useWorkbenchUiStore((s) =>
    sessionId ? s.perSession[sessionId] : undefined
  );
  return useMemo(() => {
    const a = useWorkbenchUiStore.getState();
    const sid = sessionId ?? null;
    const ui = session ?? emptySessionUi();
    return {
      ...ui,
      runsCollapsed: ui.runsCollapsed ?? false,
      dockTab: ui.dockTab ?? "activity",
      openTab: (key: string) => (sid ? a.openTab(sid, key) : undefined),
      closeTab: (key: string) => (sid ? a.closeTab(sid, key) : undefined),
      setActiveTab: (key: string | null) => (sid ? a.setActiveTab(sid, key) : undefined),
      markUnread: (runId: string) => (sid ? a.markUnread(sid, runId) : undefined),
      clearUnread: (runId: string) => (sid ? a.clearUnread(sid, runId) : undefined),
      toggleDir: (path: string) => (sid ? a.toggleDir(sid, path) : undefined),
      setDockTab: (tab: "activity" | "runs") => (sid ? a.setDockTab(sid, tab) : undefined),
      setDockCollapsed: (collapsed: boolean) =>
        sid ? a.setDockCollapsed(sid, collapsed) : undefined,
      setRunsCollapsed: (collapsed: boolean) =>
        sid ? a.setRunsCollapsed(sid, collapsed) : undefined,
      revealRuns: () => (sid ? a.revealRuns(sid) : undefined),
      revealActivity: () => (sid ? a.revealActivity(sid) : undefined),
      setChatOpen: (open: boolean) => (sid ? a.setChatOpen(sid, open) : undefined),
    };
  }, [session, sessionId]);
}
