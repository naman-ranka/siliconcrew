"use client";

import { useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import {
  ArrowRight,
  BookOpen,
  ChevronDown,
  Clock,
  Columns2,
  FolderPlus,
  Hash,
  Layers,
  MessageSquare,
  MoreHorizontal,
  Pencil,
  Plus,
  Search,
  Settings,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { useStore } from "@/lib/store";
import { useAuth } from "@/lib/auth";
import { useWorkbenchUiStore } from "@/lib/workbenchUiStore";
import { sessionsApi, threadsApi } from "@/lib/api";
import { openSession, type ViewMode } from "@/lib/nav";
import { peekAuthIntent, stashAuthIntent, takeAuthIntent } from "@/lib/authIntent";
import { clearPendingFirstPrompt } from "@/lib/firstPrompt";
import { performCreate, performPromptStart } from "./createSessionAction";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { AccountChip } from "@/components/auth/AccountChip";
import { ThemeToggle } from "@/components/workbench/ThemeToggle";
import { Logo } from "@/components/branding/Logo";
import { LandingFooter } from "@/components/branding/LandingFooter";
import { SessionCard } from "./SessionCard";
import { ThreadDrawer } from "./ThreadDrawer";
import { PromptComposer } from "./PromptComposer";
import { CreateSessionModal } from "./CreateSessionModal";
import { NamePrompt, type NamePromptProps } from "./NamePrompt";
import { LauncherContextMenu, type MenuItem } from "./LauncherContextMenu";
import { groupSwatch } from "./util";
import type { Project, Session } from "@/types";

type SortMode = "recent" | "grouped";

/**
 * The Launcher — the app's front door (`/`). Start-first: a prompt composer
 * ("What are you building?") creates a workspace and opens it in the Agent
 * view with that prompt as the first message; an empty workspace and the
 * examples screen (`/examples`) are one click away; the user's workspaces
 * follow. A session IS a workspace IS one design block; cards lead with
 * recency (revision 1), groups are tags over the existing projects API
 * (revision 2), and opening ROUTES to /w/{id} (S1).
 */
export function Launcher() {
  const router = useRouter();
  const {
    sessions,
    projects,
    sessionsLoading,
    sessionsError,
    loadSessions,
    loadProjects,
    deleteSession,
    deleteProject,
    renameSession,
    renameProject,
    createProject,
    moveSession,
    models,
    defaultModel,
    loadModels,
  } = useStore();
  const { status: authStatus, enabled: authEnabled, signIn } = useAuth();

  const [q, setQ] = useState("");
  const [sort, setSort] = useState<SortMode>("recent");
  const [selId, setSelId] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set());
  const [menu, setMenu] = useState<{ x: number; y: number; items: MenuItem[] } | null>(null);
  const [prompt, setPrompt] = useState<Omit<NamePromptProps, "onCancel"> | null>(null);
  const [creating, setCreating] = useState(false);
  const [createGroup, setCreateGroup] = useState<string | null>(null);
  const [dragId, setDragId] = useState<string | null>(null);
  const [dropTarget, setDropTarget] = useState<string | null>(null);
  const [toDelete, setToDelete] = useState<Session | null>(null);
  const [replayError, setReplayError] = useState<string | null>(null);

  // Load on mount AND when sign-in completes (same gating the old sidebar had:
  // fetching before the token restores would return an empty list).
  useEffect(() => {
    if (authStatus === "loading") return;
    loadSessions();
    loadProjects();
  }, [loadSessions, loadProjects, authStatus]);

  // The composer states which model a new workspace gets (the catalog
  // default). Public registry; loadModels no-ops once loaded.
  useEffect(() => {
    void loadModels?.();
  }, [loadModels]);

  // A prompt parked for a workspace the user never reached (its load failed
  // and they came back here) must not fire on some later visit to it.
  useEffect(() => {
    clearPendingFirstPrompt();
  }, []);

  // E2 intent replay: after sign-in completes, finish what the signed-out
  // user started (create / fork / new group) in one motion. Driven by the
  // status TRANSITION, not page load — WorkOS returns via a full-page
  // redirect to `/`, but Google/GIS signs in with no navigation at all.
  // takeAuthIntent() clears before returning, so the replay runs at most
  // once even if it fails.
  useEffect(() => {
    if (authStatus !== "signed_in") return;
    // W4/A18: the Command Surface's replay host lives in the workbench. The
    // Launcher only ROUTES this kind — peeked, left in place with its
    // original timestamp (P2-3: a re-stash restarted the 15-min abandonment
    // clock, so an intent for a session the signed-in user cannot open
    // bounced `/` → "not found" → `/` forever). The Surface's kind-scoped
    // take consumes it on arrival; the workbench drops it on "not found".
    const surface = peekAuthIntent("surfaceCommand");
    if (surface?.kind === "surfaceCommand") {
      openSession(router, surface.sessionId, { chat: null, view: "ide" });
      return;
    }
    const intent = takeAuthIntent();
    if (!intent) return;
    void (async () => {
      try {
        if (intent.kind === "create") {
          const sessionId = await performCreate(intent);
          openSession(router, sessionId, { chat: null, view: intent.posture });
        } else if (intent.kind === "startPrompt") {
          const sessionId = await performPromptStart(intent.prompt);
          openSession(router, sessionId, { chat: null, view: "agent" });
        } else if (intent.kind === "openCreate") {
          setCreateGroup(intent.group);
          setCreating(true);
        } else if (intent.kind === "fork") {
          const sessionId = await useStore.getState().forkTemplate(intent.templateId);
          openSession(router, sessionId, { chat: null, view: "ide" });
        } else if (intent.kind === "createGroup") {
          await useStore.getState().createProject(intent.name);
        }
      } catch (e) {
        // The replayed action failed for a real reason (quota, 409, network).
        // Surface it the same way the launcher surfaces load errors instead
        // of failing silently.
        setReplayError(e instanceof Error ? e.message : "Couldn't finish the signed-out action.");
      }
    })();
  }, [authStatus, router]);

  const groupColor = (projectId: string) =>
    groupSwatch(projects.findIndex((p) => p.id === projectId));
  const groupNameOf = (projectId: string | null) =>
    projectId ? projects.find((p) => p.id === projectId)?.name ?? null : null;

  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const byRecency = [...sessions].sort((a, b) => {
      const ta = new Date(a.updated_at ?? a.created_at ?? 0).getTime();
      const tb = new Date(b.updated_at ?? b.created_at ?? 0).getTime();
      return tb - ta;
    });
    if (!needle) return byRecency;
    return byRecency.filter((s) => (s.name ?? s.id).toLowerCase().includes(needle));
  }, [sessions, q]);

  const sections = useMemo(() => {
    const rows: Array<{ key: string; project: Project | null; list: Session[] }> = projects.map(
      (p) => ({ key: p.id, project: p, list: filtered.filter((s) => s.project_id === p.id) })
    );
    rows.push({
      key: "__none__",
      project: null,
      list: filtered.filter((s) => !s.project_id || !projects.some((p) => p.id === s.project_id)),
    });
    return rows;
  }, [filtered, projects]);

  const selected = sessions.find((s) => s.id === selId) ?? null;

  // ---- navigation -----------------------------------------------------------

  const open = (sessionId: string, opts?: { chat?: string | null; view?: ViewMode }) => {
    const ui = useWorkbenchUiStore.getState();
    if (opts?.view) ui.setShell(sessionId, opts.view);
    // S4 resolved: "Open in Chat" genuinely opens the agent shell now; "ide"
    // stays the fallback when no shell preference is stored.
    const view = opts?.view ?? ui.perSession[sessionId]?.shell ?? "ide";
    openSession(router, sessionId, { chat: opts?.chat ?? null, view });
  };

  const newChat = async (sessionId: string) => {
    try {
      const thread = await threadsApi.create(sessionId);
      open(sessionId, { chat: thread.id });
    } catch {
      // Creation failed (offline / stale session) — still land in the workspace.
      open(sessionId);
    }
  };

  const selectSessionCard = (id: string) => setSelId(id);

  // Prompt-first start: a signed-out hosted visitor signs in first (the
  // startPrompt intent replays above); everyone else creates the workspace
  // now and lands in the Agent view, where the prompt is sent as the first
  // message (lib/firstPrompt). Errors reject back into the composer.
  const startFromPrompt = async (prompt: string) => {
    if (authEnabled && authStatus === "anonymous") {
      stashAuthIntent({ kind: "startPrompt", prompt });
      void signIn();
      return;
    }
    const sessionId = await performPromptStart(prompt);
    openSession(router, sessionId, { chat: null, view: "agent" });
    return "routed" as const;
  };
  const defaultModelLabel =
    (models ?? []).find((m) => m.id === defaultModel)?.label ?? null;

  // Drag-to-group: optimistic move, reverted on server failure.
  const moveToGroup = async (sessionId: string, projectId: string | null) => {
    // Revert scope: ONLY the moved session's project_id — restoring the whole
    // snapshot would clobber concurrent renames/moves that landed meanwhile.
    const prevProject =
      useStore.getState().sessions.find((s) => s.id === sessionId)?.project_id ?? null;
    const apply = (pid: string | null) =>
      useStore.setState((st) => ({
        sessions: st.sessions.map((s) => (s.id === sessionId ? { ...s, project_id: pid } : s)),
      }));
    apply(projectId);
    try {
      await sessionsApi.patch(sessionId, { project_id: projectId });
    } catch {
      apply(prevProject);
    }
  };

  // ---- menus ----------------------------------------------------------------

  const openSessionMenu = (e: React.MouseEvent, s: Session) => {
    e.preventDefault();
    e.stopPropagation();
    setMenu({
      x: e.clientX,
      y: e.clientY,
      items: [
        { label: "Open in Chat", icon: MessageSquare, onClick: () => open(s.id, { view: "agent" }) },
        { label: "Open in IDE", icon: Columns2, onClick: () => open(s.id, { view: "ide" }) },
        { label: "New chat", icon: Plus, onClick: () => void newChat(s.id) },
        { sep: true },
        {
          label: "Rename",
          icon: Pencil,
          onClick: () =>
            setPrompt({
              title: "Rename session",
              initial: s.name ?? s.id,
              cta: "Rename",
              onConfirm: (v) => {
                void renameSession(s.id, v);
                setPrompt(null);
              },
            }),
        },
        {
          label: "Move to group",
          icon: Layers,
          submenu: [
            ...projects.map((p) => ({
              label: p.name,
              dot: groupColor(p.id),
              check: s.project_id === p.id,
              onClick: () => void moveSession(s.id, p.id),
            })),
            { label: "Ungrouped", icon: Hash, check: !s.project_id, onClick: () => void moveSession(s.id, null) },
            {
              label: "New group…",
              icon: Plus,
              onClick: () =>
                setPrompt({
                  title: "New group",
                  placeholder: "group name",
                  cta: "Create",
                  onConfirm: (v) => {
                    createProject(v)
                      .then((p) => moveSession(s.id, p.id))
                      .catch((e) =>
                        setReplayError(e instanceof Error ? e.message : "Couldn't create the group.")
                      );
                    setPrompt(null);
                  },
                }),
            },
          ],
        },
        { sep: true },
        { label: "Delete", icon: Trash2, danger: true, onClick: () => setToDelete(s) },
      ],
    });
  };

  const openGroupMenu = (e: React.MouseEvent, project: Project) => {
    e.preventDefault();
    e.stopPropagation();
    setMenu({
      x: e.clientX,
      y: e.clientY,
      items: [
        { label: "New session here", icon: Plus, onClick: () => startCreate(project.name) },
        {
          label: "Rename group",
          icon: Pencil,
          onClick: () =>
            setPrompt({
              title: "Rename group",
              initial: project.name,
              cta: "Rename",
              onConfirm: (v) => {
                void renameProject(project.id, v);
                setPrompt(null);
              },
            }),
        },
        { sep: true },
        {
          label: "Delete group",
          icon: Trash2,
          danger: true,
          hint: "keeps sessions",
          onClick: () => void deleteProject(project.id),
        },
      ],
    });
  };

  const openBgMenu = (e: React.MouseEvent) => {
    // Only for right-clicks on the launcher background itself.
    e.preventDefault();
    setMenu({
      x: e.clientX,
      y: e.clientY,
      items: [
        { label: "New session", icon: Plus, onClick: () => startCreate(null) },
        {
          label: "New group",
          icon: FolderPlus,
          onClick: () =>
            setPrompt({
              title: "New group",
              placeholder: "group name",
              cta: "Create",
              onConfirm: (v) => {
                createGroupGated(v);
                setPrompt(null);
              },
            }),
        },
      ],
    });
  };

  // Group creation shared by the bg context menu and the grouped view's
  // "New group" button. E2 gate: signed-out users sign in first (the intent
  // replays); other failures surface instead of vanishing into a void'd
  // promise (they were fully silent before this wave).
  const createGroupGated = (v: string) => {
    if (authEnabled && authStatus === "anonymous") {
      stashAuthIntent({ kind: "createGroup", name: v });
      void signIn();
      return;
    }
    createProject(v).catch((e) =>
      setReplayError(e instanceof Error ? e.message : "Couldn't create the group.")
    );
  };

  const startCreate = (groupName: string | null) => {
    // Pre-modal gate (ported from PR #38): a signed-out user signs in BEFORE
    // seeing the form — no filling out a modal that can't submit. The replay
    // reopens the modal (group preserved) when sign-in completes; the modal's
    // own submit gate still covers its workbench (NavRail) mount.
    if (authEnabled && authStatus === "anonymous") {
      stashAuthIntent({ kind: "openCreate", group: groupName });
      void signIn();
      return;
    }
    setCreateGroup(groupName);
    setCreating(true);
  };

  const toggleSection = (key: string) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  const confirmDelete = async () => {
    if (!toDelete) return;
    await deleteSession(toDelete.id);
    if (selId === toDelete.id) setSelId(null);
    setToDelete(null);
  };

  const cardFor = (s: Session, showTag: boolean) => (
    <SessionCard
      key={s.id}
      session={s}
      selected={s.id === selId}
      groupName={showTag ? groupNameOf(s.project_id) : null}
      groupColor={showTag && s.project_id ? groupColor(s.project_id) : null}
      onSelect={() => selectSessionCard(s.id)}
      onOpen={() => open(s.id)}
      onMenu={(e) => openSessionMenu(e, s)}
      dragging={dragId === s.id}
      onDragStart={() => setDragId(s.id)}
      onDragEnd={() => {
        setDragId(null);
        setDropTarget(null);
      }}
    />
  );

  const isEmpty = !sessionsLoading && sessions.length === 0 && !sessionsError;
  const isBooting = sessionsLoading && sessions.length === 0;

  return (
    <div data-testid="launcher" className="h-full flex bg-surface-0">
      <div className="flex-1 min-w-0 flex flex-col">
        {/* Toolbar */}
        <header className="h-14 px-6 flex items-center gap-3 border-b border-border shrink-0">
          <div className="flex items-center gap-2 shrink-0">
            <div className="w-6 h-6 rounded-md bg-primary/15 grid place-items-center text-primary">
              <Logo className="h-3.5 w-3.5" />
            </div>
            <span className="text-[13px] font-semibold tracking-tight hidden md:block">
              SiliconCrew
            </span>
          </div>
          <div className="relative flex-1 max-w-[420px] ml-2">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground/70" />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="Search workspaces…"
              aria-label="Search workspaces"
              className="w-full h-9 pl-9 pr-3 rounded-lg border border-border bg-surface-1 text-sm outline-none focus:border-primary/50 placeholder:text-muted-foreground/50"
            />
          </div>
          <div className="ml-auto flex items-center gap-2">
            <AccountChip />
            <ThemeToggle />
            <Button
              variant="ghost"
              size="icon"
              className="h-8 w-8"
              aria-label="Skills"
              title="Skills"
              data-testid="open-skills"
              onClick={() => router.push("/skills")}
            >
              <BookOpen className="h-4 w-4" />
            </Button>
            <Button
              variant="ghost"
              size="icon"
              className="h-8 w-8"
              aria-label="Settings"
              data-testid="open-settings"
              onClick={() => useStore.getState().setSettingsOpen(true)}
            >
              <Settings className="h-4 w-4" />
            </Button>
          </div>
        </header>

        {/* Post-sign-in replay / group-create failures — dismissible, honest. */}
        {replayError && (
          <div
            role="alert"
            className="mx-6 mt-3 flex items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-[12.5px] text-foreground"
          >
            <span className="min-w-0 flex-1 truncate">{replayError}</span>
            <button
              type="button"
              aria-label="Dismiss"
              onClick={() => setReplayError(null)}
              className="shrink-0 rounded p-0.5 text-muted-foreground hover:text-foreground"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}

        {/* Content: start first, then the user's workspaces. */}
        <div className="flex-1 overflow-y-auto px-6" onContextMenu={openBgMenu}>
          <div className="max-w-[860px] w-full mx-auto pt-12 pb-6">
            <section aria-labelledby="launcher-start-heading">
              <h1
                id="launcher-start-heading"
                className="text-[22px] font-semibold tracking-tight"
              >
                What are you building?
              </h1>
              <p className="mt-1.5 mb-4 text-[13px] text-muted-foreground">
                Describe a block. The agent writes the spec, RTL and testbench, then lints,
                simulates and synthesizes it on open tools: Icarus, Verilator, Yosys, OpenROAD.
              </p>
              <PromptComposer
                onStart={startFromPrompt}
                modelLabel={defaultModelLabel}
                signInNote={authEnabled && authStatus === "anonymous"}
              />
              <div className="mt-3 flex flex-wrap items-center gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  className="h-8"
                  data-testid="launcher-empty-workspace"
                  onClick={() => startCreate(null)}
                >
                  <Plus className="h-3.5 w-3.5 mr-1.5" /> Empty workspace
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  className="h-8"
                  data-testid="launcher-open-examples"
                  onClick={() => router.push("/examples")}
                >
                  <Sparkles className="h-3.5 w-3.5 mr-1.5" /> Start from an example
                </Button>
              </div>
            </section>

            <section aria-label="Your workspaces" className="mt-12">
              {isBooting ? (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  {[0, 1, 2, 3].map((i) => (
                    <Skeleton key={i} className="h-[86px] rounded-lg" />
                  ))}
                </div>
              ) : sessionsError && sessions.length === 0 ? (
                <div className="py-10 text-center">
                  <p className="text-sm text-muted-foreground">{sessionsError}</p>
                  <Button variant="outline" size="sm" className="mt-3" onClick={() => loadSessions()}>
                    Retry
                  </Button>
                </div>
              ) : isEmpty ? (
                // No workspaces yet: the composer above IS the empty state; one
                // quiet line points at the finished examples.
                <p data-testid="launcher-empty" className="text-[12.5px] text-muted-foreground">
                  No workspaces yet. Describe a block above, or{" "}
                  <button
                    type="button"
                    onClick={() => router.push("/examples")}
                    className="text-primary hover:underline"
                  >
                    open a finished example
                    <ArrowRight className="inline h-3 w-3 ml-0.5 -mt-px" />
                  </button>
                </p>
              ) : (
                <>
                  <div className="flex items-center gap-2 mb-3">
                    <h2 className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                      Workspaces
                    </h2>
                    <span className="text-[11px] text-muted-foreground/50 tabular-nums">
                      {sessions.length}
                    </span>
                    <div className="ml-auto">
                      <div className="flex items-center gap-0.5 p-0.5 rounded-md bg-surface-2">
                        <button
                          type="button"
                          onClick={() => setSort("recent")}
                          className={cn(
                            "flex items-center gap-1.5 h-7 px-2.5 rounded text-[11.5px]",
                            sort === "recent"
                              ? "bg-surface-0 shadow-sm text-foreground"
                              : "text-muted-foreground hover:text-foreground"
                          )}
                        >
                          <Clock className="h-3.5 w-3.5" /> Recent
                        </button>
                        <button
                          type="button"
                          onClick={() => setSort("grouped")}
                          className={cn(
                            "flex items-center gap-1.5 h-7 px-2.5 rounded text-[11.5px]",
                            sort === "grouped"
                              ? "bg-surface-0 shadow-sm text-foreground"
                              : "text-muted-foreground hover:text-foreground"
                          )}
                        >
                          <Layers className="h-3.5 w-3.5" /> Grouped
                        </button>
                      </div>
                    </div>
                  </div>
                  {filtered.length === 0 ? (
                    <div className="grid place-items-center py-24 text-center">
                      <div className="w-11 h-11 rounded-xl bg-surface-2 grid place-items-center mb-3">
                        <Search className="h-5 w-5 text-muted-foreground/60" />
                      </div>
                      <div className="text-sm font-medium">No workspaces match &ldquo;{q}&rdquo;</div>
                      <button
                        type="button"
                        onClick={() => startCreate(null)}
                        className="mt-2 text-[12px] text-primary hover:underline"
                      >
                        Create one →
                      </button>
                    </div>
                  ) : sort === "recent" ? (
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                      {filtered.map((s) => cardFor(s, true))}
                    </div>
                  ) : (
                    <div className="space-y-7">
                      {sections.map(({ key, project, list }) => {
                        if (!project && list.length === 0 && !dragId) return null;
                        const col = collapsed.has(key);
                        return (
                          <div
                            key={key}
                            onDragOver={(e) => {
                              if (dragId) {
                                e.preventDefault();
                                setDropTarget(key);
                              }
                            }}
                            onDragLeave={() => setDropTarget((t) => (t === key ? null : t))}
                            onDrop={(e) => {
                              e.preventDefault();
                              if (dragId) void moveToGroup(dragId, project?.id ?? null);
                              setDragId(null);
                              setDropTarget(null);
                            }}
                            className={cn(
                              "rounded-lg -mx-2 px-2 py-1 transition-colors",
                              dragId && dropTarget === key && "bg-primary/5 ring-1 ring-primary/30"
                            )}
                          >
                            <div className="flex items-center gap-2 mb-3 group/h">
                              <button
                                type="button"
                                onClick={() => toggleSection(key)}
                                onContextMenu={project ? (e) => openGroupMenu(e, project) : undefined}
                                className="flex items-center gap-2 min-w-0"
                              >
                                <ChevronDown
                                  className={cn(
                                    "h-3.5 w-3.5 text-muted-foreground/60 transition-transform",
                                    col && "-rotate-90"
                                  )}
                                />
                                {project ? (
                                  <span
                                    className="h-2.5 w-2.5 rounded-full"
                                    style={{ background: groupColor(project.id) }}
                                  />
                                ) : (
                                  <Hash className="h-3.5 w-3.5 text-muted-foreground/60" />
                                )}
                                <span className="text-[12.5px] font-semibold text-foreground/90">
                                  {project ? project.name : "Ungrouped"}
                                </span>
                                <span className="text-[11px] text-muted-foreground/50 tabular-nums">
                                  {list.length}
                                </span>
                              </button>
                              {project && (
                                <button
                                  type="button"
                                  aria-label={`Group actions for ${project.name}`}
                                  onClick={(e) => openGroupMenu(e, project)}
                                  className="h-6 w-6 grid place-items-center rounded-md text-muted-foreground opacity-0 group-hover/h:opacity-100 hover:bg-surface-2"
                                >
                                  <MoreHorizontal className="h-4 w-4" />
                                </button>
                              )}
                              <button
                                type="button"
                                onClick={() => startCreate(project?.name ?? null)}
                                className="ml-auto inline-flex items-center gap-1 text-[11px] text-muted-foreground/70 hover:text-foreground opacity-0 group-hover/h:opacity-100"
                              >
                                <Plus className="h-3 w-3" /> Add
                              </button>
                            </div>
                            {!col &&
                              (list.length === 0 ? (
                                <div className="rounded-lg border border-dashed border-border/70 py-6 text-center text-[11px] text-muted-foreground/60">
                                  Drop a workspace here, or{" "}
                                  <button
                                    type="button"
                                    onClick={() => startCreate(project?.name ?? null)}
                                    className="text-primary hover:underline"
                                  >
                                    add one
                                  </button>
                                </div>
                              ) : (
                                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                                  {list.map((s) => cardFor(s, false))}
                                </div>
                              ))}
                          </div>
                        );
                      })}
                      <button
                        type="button"
                        onClick={() =>
                          setPrompt({
                            title: "New group",
                            placeholder: "group name",
                            cta: "Create",
                            onConfirm: (v) => {
                              createGroupGated(v);
                              setPrompt(null);
                            },
                          })
                        }
                        className="inline-flex items-center gap-1.5 text-[12px] text-muted-foreground/70 hover:text-foreground"
                      >
                        <FolderPlus className="h-3.5 w-3.5" /> New group
                      </button>
                    </div>
                  )}
                </>
              )}
            </section>
            <LandingFooter />
          </div>
        </div>
      </div>

      {/* Right-hand slide-over — the selected session's thread drawer. */}
      {selected ? (
        <ThreadDrawer
          session={selected}
          groupName={groupNameOf(selected.project_id)}
          groupColor={selected.project_id ? groupColor(selected.project_id) : null}
          onClose={() => setSelId(null)}
          onOpen={(opts) => open(selected.id, opts)}
          onNewChat={() => void newChat(selected.id)}
        />
      ) : null}

      {/* Overlays */}
      {menu && <LauncherContextMenu {...menu} onClose={() => setMenu(null)} />}
      {prompt && <NamePrompt {...prompt} onCancel={() => setPrompt(null)} />}
      {creating && (
        <CreateSessionModal presetGroup={createGroup} onClose={() => setCreating(false)} />
      )}

      {/* Delete confirm — same pattern the old sidebar used. */}
      <Dialog open={!!toDelete} onOpenChange={(o) => !o && setToDelete(null)}>
        <DialogContent className="bg-surface-1 border-border">
          <DialogHeader>
            <DialogTitle>{toDelete?.attached_root ? "Detach session" : "Delete session"}</DialogTitle>
            <DialogDescription className="text-muted-foreground">
              {toDelete?.attached_root ? (
                <>
                  Remove &quot;{toDelete?.name ?? toDelete?.id}&quot; and its chats? Its files in{" "}
                  <span className="font-mono">{toDelete.attached_root}</span> are not touched,
                  including run directories and manifest.json.
                </>
              ) : (
                <>
                  Are you sure you want to delete &quot;{toDelete?.name ?? toDelete?.id}&quot;? The
                  workspace and its chats are removed. This cannot be undone.
                </>
              )}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setToDelete(null)} className="border-border">
              Cancel
            </Button>
            <Button variant="destructive" onClick={() => void confirmDelete()}>
              {toDelete?.attached_root ? "Detach" : "Delete"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
