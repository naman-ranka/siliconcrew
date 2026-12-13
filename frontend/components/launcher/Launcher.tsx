"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  BookOpen,
  ChevronDown,
  CircleDot,
  Clock,
  FolderPlus,
  Github,
  Hash,
  Layers,
  MessageSquare,
  MoreHorizontal,
  Pencil,
  Plus,
  Search,
  Settings,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { useStore } from "@/lib/store";
import { useAuth } from "@/lib/auth";
import { sessionsApi, threadsApi, workbenchApi } from "@/lib/api";
import { openSession } from "@/lib/nav";
import { peekAuthIntent, stashAuthIntent, takeAuthIntent } from "@/lib/authIntent";
import { performCreate } from "./createSessionAction";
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
import { REPO_URL, ISSUES_URL } from "@/components/branding/links";
import { WorkspaceRow, ROW_GRID } from "./WorkspaceRow";
import { ThreadDrawer } from "./ThreadDrawer";
import { TemplatePreview } from "./TemplatePreview";
import { CreateSessionModal } from "./CreateSessionModal";
import { NamePrompt, type NamePromptProps } from "./NamePrompt";
import { LauncherContextMenu, type MenuItem } from "./LauncherContextMenu";
import { groupSwatch } from "./util";
import type { Project, Session, TemplateSummary, WorkspaceRunFacts } from "@/types";

type SortMode = "recent" | "grouped";

/** Example chips on the empty home: a handful, the rest live at /examples. */
const EMPTY_CHIPS = 4;
/** Upload Verilog: how many "-N" suffixes to try when the file's name is taken. */
const UPLOAD_NAME_ATTEMPTS = 20;

/**
 * Home (`/`): open a workspace fast. Search has focus on load; typing filters,
 * ↑↓ move the selection, Enter opens it; one click on a row opens it
 * (`/w/{sid}`). Each row shows per-RUN facts (design top + clock, last sim,
 * last synth) read once on load and on window focus from the read-only
 * `GET /api/run-facts` — never polled (invariant 6), never a workspace-level
 * verdict (invariant 4). Examples live behind the top-bar link.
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
    templates,
    templatesError,
    loadTemplates,
    forkTemplate,
  } = useStore();
  const { status: authStatus, enabled: authEnabled, signIn } = useAuth();

  const [q, setQ] = useState("");
  const [sort, setSort] = useState<SortMode>("recent");
  const [sel, setSel] = useState(0);
  const [drawerId, setDrawerId] = useState<string | null>(null);
  const [selTemplate, setSelTemplate] = useState<TemplateSummary | null>(null);
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set());
  const [menu, setMenu] = useState<{ x: number; y: number; items: MenuItem[] } | null>(null);
  const [prompt, setPrompt] = useState<Omit<NamePromptProps, "onCancel"> | null>(null);
  const [creating, setCreating] = useState(false);
  const [createGroup, setCreateGroup] = useState<string | null>(null);
  const [dragId, setDragId] = useState<string | null>(null);
  const [dropTarget, setDropTarget] = useState<string | null>(null);
  const [toDelete, setToDelete] = useState<Session | null>(null);
  const [replayError, setReplayError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [facts, setFacts] = useState<Record<string, WorkspaceRunFacts> | null>(null);
  const factsSeq = useRef(0);
  const uploadRef = useRef<HTMLInputElement>(null);

  // Load on mount AND when sign-in completes (fetching before the token
  // restores would return an empty list).
  useEffect(() => {
    if (authStatus === "loading") return;
    loadSessions();
    loadProjects();
  }, [loadSessions, loadProjects, authStatus]);

  // Templates are PUBLIC (no auth gate): the empty state's example chips.
  useEffect(() => {
    loadTemplates();
  }, [loadTemplates]);

  // Run facts: once on load and on window focus — never polled. SWR: a failed
  // refresh keeps the last good facts; only the newest request may land.
  const loadFacts = useCallback(() => {
    const seq = ++factsSeq.current;
    sessionsApi
      .runFacts()
      .then((f) => {
        if (seq === factsSeq.current && f && typeof f === "object") setFacts(f);
      })
      .catch(() => {
        /* keep last good facts; rows show "—" until a read succeeds */
      });
  }, []);
  useEffect(() => {
    if (authStatus === "loading") return;
    loadFacts();
    const onFocus = () => loadFacts();
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [authStatus, loadFacts]);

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
      openSession(router, surface.sessionId);
      return;
    }
    const intent = takeAuthIntent();
    if (!intent) return;
    void (async () => {
      try {
        if (intent.kind === "create") {
          const sessionId = await performCreate(intent);
          openSession(router, sessionId);
        } else if (intent.kind === "openCreate") {
          setCreateGroup(intent.group);
          setCreating(true);
        } else if (intent.kind === "fork") {
          const sessionId = await useStore.getState().forkTemplate(intent.templateId);
          openSession(router, sessionId);
        } else if (intent.kind === "createGroup") {
          await useStore.getState().createProject(intent.name);
        }
      } catch (e) {
        // The replayed action failed for a real reason (quota, 409, network).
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
    return byRecency.filter((s) => {
      const top = facts?.[s.id]?.top ?? "";
      return (s.name ?? s.id).toLowerCase().includes(needle) || top.toLowerCase().includes(needle);
    });
  }, [sessions, q, facts]);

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

  // The rows the user can SEE, in display order — what ↑↓ walk and Enter
  // opens (A14: grouped order, collapsed groups excluded).
  const visible = useMemo(
    () =>
      sort === "recent"
        ? filtered
        : sections.flatMap(({ key, list }) => (collapsed.has(key) ? [] : list)),
    [sort, filtered, sections, collapsed]
  );
  const selIndex = Math.min(sel, Math.max(0, visible.length - 1));
  const selectedRow = visible[selIndex] ?? null;

  // A new query or view starts the selection at the first visible row.
  useEffect(() => setSel(0), [q, sort]);

  const drawerSession = sessions.find((s) => s.id === drawerId) ?? null;

  // ---- navigation -----------------------------------------------------------

  const open = (sessionId: string, opts?: { chat?: string | null }) => {
    openSession(router, sessionId, { chat: opts?.chat ?? null });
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

  const onSearchKey = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setSel(Math.min(selIndex + 1, Math.max(0, visible.length - 1)));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setSel(Math.max(selIndex - 1, 0));
    } else if (e.key === "Enter") {
      if (e.nativeEvent.isComposing) return;
      e.preventDefault();
      if (selectedRow) open(selectedRow.id);
    }
  };

  const showExample = (t: TemplateSummary) => {
    setDrawerId(null);
    setSelTemplate(t);
  };
  const showChats = (id: string) => {
    setSelTemplate(null);
    setDrawerId(id);
  };

  // Fork → new user-owned session, then route straight into it. Errors bubble
  // to the preview (e.g. a hosted deployment returns 400).
  const forkExample = async (templateId: string) => {
    const sessionId = await forkTemplate(templateId);
    open(sessionId);
  };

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
        { label: "Chats…", icon: MessageSquare, onClick: () => showChats(s.id) },
        { label: "New chat", icon: Plus, onClick: () => void newChat(s.id) },
        { sep: true },
        {
          label: "Rename",
          icon: Pencil,
          onClick: () =>
            setPrompt({
              title: "Rename workspace",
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
        { label: "New workspace here", icon: Plus, onClick: () => startCreate(project.name) },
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
          hint: "keeps workspaces",
          onClick: () => void deleteProject(project.id),
        },
      ],
    });
  };

  const newGroupPrompt = () =>
    setPrompt({
      title: "New group",
      placeholder: "group name",
      cta: "Create",
      onConfirm: (v) => {
        createGroupGated(v);
        setPrompt(null);
      },
    });

  const openBgMenu = (e: React.MouseEvent) => {
    // Only for right-clicks on the home background itself.
    e.preventDefault();
    setMenu({
      x: e.clientX,
      y: e.clientY,
      items: [
        { label: "New workspace", icon: Plus, onClick: () => startCreate(null) },
        { label: "New group", icon: FolderPlus, onClick: newGroupPrompt },
      ],
    });
  };

  // Group creation shared by the bg context menu and the grouped view's
  // "New group" button. E2 gate: signed-out users sign in first (the intent
  // replays); other failures surface instead of vanishing.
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
    // seeing the form. The replay reopens the modal (group preserved).
    if (authEnabled && authStatus === "anonymous") {
      stashAuthIntent({ kind: "openCreate", group: groupName });
      void signIn();
      return;
    }
    setCreateGroup(groupName);
    setCreating(true);
  };

  // Upload Verilog (empty home): a workspace named after the first file, the
  // files uploaded into it, then open it. Signed-out users sign in first
  // (files can't survive the redirect, so they land in the create form).
  const startUpload = () => {
    if (authEnabled && authStatus === "anonymous") {
      startCreate(null);
      return;
    }
    uploadRef.current?.click();
  };
  const onUploadPicked = async (list: FileList | null) => {
    const files = list ? Array.from(list) : [];
    if (uploadRef.current) uploadRef.current.value = "";
    if (files.length === 0) return;
    setUploading(true);
    setReplayError(null);
    const base = files[0].name.replace(/\.[^.]+$/, "");
    // Workspace names are unique (create answers 409 on a taken name), and a
    // designer uploading uart.v twice wants a second workspace, not an error:
    // try base, base-2, base-3 … (bounded).
    let sessionId: string | null = null;
    try {
      for (let n = 1; n <= UPLOAD_NAME_ATTEMPTS && sessionId === null; n++) {
        try {
          sessionId = await performCreate({ name: n === 1 ? base : `${base}-${n}`, group: "" });
        } catch (e) {
          if ((e as { status?: number }).status !== 409 || n === UPLOAD_NAME_ATTEMPTS) throw e;
        }
      }
    } catch (e) {
      setReplayError(e instanceof Error ? e.message : "Couldn't create a workspace for the files.");
      setUploading(false);
      void loadSessions();
      return;
    }
    if (sessionId === null) return; // unreachable: the loop either sets it or throws
    try {
      await workbenchApi.uploadFiles(sessionId, files);
    } catch (e) {
      // The workspace exists — open it anyway and say exactly what failed,
      // rather than leaving an orphan the user never sees.
      const detail = e instanceof Error ? e.message : null;
      useStore.getState().pushToast(
        {
          kind: "error",
          title: `Created workspace "${sessionId}", but uploading ${
            files.length === 1 ? files[0].name : `${files.length} files`
          } failed. Upload them again from the file explorer.`,
          detail: detail ?? undefined,
        },
        0
      );
    }
    void loadSessions();
    open(sessionId);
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
    if (drawerId === toDelete.id) setDrawerId(null);
    setToDelete(null);
  };

  const rowFor = (s: Session, showTag: boolean) => (
    <WorkspaceRow
      key={s.id}
      session={s}
      facts={facts?.[s.id]}
      selected={selectedRow?.id === s.id}
      groupName={showTag ? groupNameOf(s.project_id) : null}
      groupColor={showTag && s.project_id ? groupColor(s.project_id) : null}
      onOpen={() => open(s.id)}
      onHover={() => {
        const i = visible.findIndex((v) => v.id === s.id);
        if (i >= 0 && i !== selIndex) setSel(i);
      }}
      onMenu={(e) => openSessionMenu(e, s)}
      draggable={sort === "grouped"}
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

  const tableHeader = (
    <div
      className={cn(
        ROW_GRID,
        "h-9 px-3.5 text-[11.5px] text-muted-foreground border-b border-border"
      )}
    >
      <span>Workspace</span>
      <span>Design</span>
      <span>Last sim</span>
      <span>Last synth</span>
      <span />
    </div>
  );

  return (
    <div data-testid="launcher" className="h-full flex bg-surface-0">
      <div className="flex-1 min-w-0 flex flex-col">
        {/* Top bar */}
        <header className="h-14 px-6 flex items-center gap-3 border-b border-border shrink-0">
          <div className="flex items-center gap-2 shrink-0">
            <div className="w-6 h-6 rounded-md bg-primary/15 grid place-items-center text-primary">
              <Logo className="h-3.5 w-3.5" />
            </div>
            <span className="text-[13px] font-semibold tracking-tight">SiliconCrew</span>
          </div>
          <div className="ml-auto flex items-center gap-1.5">
            {sessions.length > 0 && (
              <div className="flex items-center gap-0.5 p-0.5 rounded-md bg-surface-2 mr-1">
                {(
                  [
                    ["recent", Clock, "Recent"],
                    ["grouped", Layers, "Grouped"],
                  ] as const
                ).map(([mode, Icon, label]) => (
                  <button
                    key={mode}
                    type="button"
                    aria-pressed={sort === mode}
                    onClick={() => setSort(mode)}
                    className={cn(
                      "flex items-center gap-1.5 h-7 px-2.5 rounded text-[11.5px]",
                      sort === mode
                        ? "bg-surface-0 shadow-sm text-foreground"
                        : "text-muted-foreground hover:text-foreground"
                    )}
                  >
                    <Icon className="h-3.5 w-3.5" /> {label}
                  </button>
                ))}
              </div>
            )}
            <Link
              href="/examples"
              data-testid="examples-link"
              className="h-8 px-2.5 inline-flex items-center rounded-md text-[13px] text-muted-foreground hover:text-foreground hover:bg-surface-2"
            >
              Examples
            </Link>
            <a
              href={REPO_URL}
              target="_blank"
              rel="noreferrer noopener"
              aria-label="GitHub repository"
              title="GitHub repository"
              className="h-8 w-8 grid place-items-center rounded-md text-muted-foreground hover:text-foreground hover:bg-surface-2"
            >
              <Github className="h-4 w-4" />
            </a>
            <a
              href={ISSUES_URL}
              target="_blank"
              rel="noreferrer noopener"
              aria-label="Issues"
              title="Issues"
              className="h-8 w-8 grid place-items-center rounded-md text-muted-foreground hover:text-foreground hover:bg-surface-2"
            >
              <CircleDot className="h-4 w-4" />
            </a>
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
              title="Settings"
              data-testid="open-settings"
              onClick={() => useStore.getState().setSettingsOpen(true)}
            >
              <Settings className="h-4 w-4" />
            </Button>
            <ThemeToggle />
            <AccountChip />
            {!isEmpty && (
              <Button
                variant="outline"
                size="sm"
                className="h-8 px-3 ml-1"
                onClick={() => startCreate(null)}
              >
                <Plus className="h-4 w-4 mr-1" /> New workspace
              </Button>
            )}
          </div>
        </header>

        {/* Post-sign-in replay / group-create / upload failures — dismissible, honest. */}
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

        <div className="flex-1 overflow-y-auto px-6 pt-12 pb-10" onContextMenu={openBgMenu}>
          <div className="max-w-[920px] w-full mx-auto">
            {/* Search: focused on load; type, ↑↓, Enter opens. */}
            <div className="relative">
              <Search className="absolute left-4 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground/70" />
              <input
                autoFocus
                value={q}
                onChange={(e) => setQ(e.target.value)}
                onKeyDown={onSearchKey}
                placeholder="Open a workspace…"
                aria-label="Open a workspace"
                role="combobox"
                aria-expanded={visible.length > 0}
                aria-controls="workspace-list"
                aria-activedescendant={selectedRow ? `ws-row-${selectedRow.id}` : undefined}
                data-testid="workspace-search"
                className="w-full h-12 pl-11 pr-20 rounded-lg border border-border bg-surface-1 text-[14px] outline-none focus:border-primary/60 focus:ring-2 focus:ring-primary/15 placeholder:text-muted-foreground/60"
              />
              {selectedRow && (
                <span className="absolute right-4 top-1/2 -translate-y-1/2 text-[11.5px] text-muted-foreground pointer-events-none">
                  ↵ open
                </span>
              )}
            </div>

            <div className="mt-6">
              {isBooting ? (
                <div className="space-y-2">
                  {[0, 1, 2, 3].map((i) => (
                    <Skeleton key={i} className="h-12 rounded-md" />
                  ))}
                </div>
              ) : sessionsError && sessions.length === 0 ? (
                <div className="py-16 text-center">
                  <p className="text-sm text-muted-foreground">{sessionsError}</p>
                  <Button variant="outline" size="sm" className="mt-3" onClick={() => loadSessions()}>
                    Retry
                  </Button>
                </div>
              ) : isEmpty ? (
                <EmptyHome
                  templates={templates}
                  templatesError={templatesError}
                  uploading={uploading}
                  onCreate={() => startCreate(null)}
                  onUpload={startUpload}
                  onExample={showExample}
                  onRetryTemplates={() => loadTemplates()}
                />
              ) : filtered.length === 0 ? (
                <div className="py-16 text-center text-[13px] text-muted-foreground">
                  No workspaces match &ldquo;{q}&rdquo;.{" "}
                  <button
                    type="button"
                    onClick={() => startCreate(null)}
                    className="text-primary hover:underline"
                  >
                    Create one
                  </button>
                </div>
              ) : (
                <div id="workspace-list" role="listbox" aria-label="Workspaces">
                  {tableHeader}
                  {sort === "recent" ? (
                    filtered.map((s) => rowFor(s, true))
                  ) : (
                    <>
                      {sections.map(({ key, project, list }) => {
                        if (!project && list.length === 0 && !dragId) return null;
                        const col = collapsed.has(key);
                        return (
                          <div
                            key={key}
                            role="group"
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
                              "transition-colors",
                              dragId && dropTarget === key && "bg-primary/5 ring-1 ring-primary/30"
                            )}
                          >
                            <div className="flex items-center gap-2 h-9 px-3.5 mt-2 group/h">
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
                                    className="h-2 w-2 rounded-full"
                                    style={{ background: groupColor(project.id) }}
                                  />
                                ) : (
                                  <Hash className="h-3.5 w-3.5 text-muted-foreground/60" />
                                )}
                                <span className="text-[12px] font-semibold text-foreground/90">
                                  {project ? project.name : "Ungrouped"}
                                </span>
                                <span className="text-[11px] text-muted-foreground/60 tabular-nums">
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
                                <div className="mx-3.5 mb-1 rounded-md border border-dashed border-border/70 py-3 text-center text-[11px] text-muted-foreground/60">
                                  Drop a workspace here
                                </div>
                              ) : (
                                list.map((s) => rowFor(s, false))
                              ))}
                          </div>
                        );
                      })}
                      <button
                        type="button"
                        onClick={newGroupPrompt}
                        className="mt-4 ml-3.5 inline-flex items-center gap-1.5 text-[12px] text-muted-foreground/70 hover:text-foreground"
                      >
                        <FolderPlus className="h-3.5 w-3.5" /> New group
                      </button>
                    </>
                  )}
                </div>
              )}
            </div>
          </div>
        </div>
      </div>

      <input
        ref={uploadRef}
        type="file"
        multiple
        accept=".v,.sv,.vh,.svh"
        className="hidden"
        data-testid="upload-verilog-input"
        onChange={(e) => void onUploadPicked(e.target.files)}
      />

      {/* Right-hand slide-over — an example preview OR a workspace's chats
          (mutually exclusive; one lazy hydration for the chosen item only). */}
      {selTemplate ? (
        <TemplatePreview
          template={selTemplate}
          onClose={() => setSelTemplate(null)}
          onFork={forkExample}
        />
      ) : drawerSession ? (
        <ThreadDrawer
          session={drawerSession}
          groupName={groupNameOf(drawerSession.project_id)}
          groupColor={drawerSession.project_id ? groupColor(drawerSession.project_id) : null}
          onClose={() => setDrawerId(null)}
          onOpen={(opts) => open(drawerSession.id, opts)}
          onNewChat={() => void newChat(drawerSession.id)}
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

/**
 * Empty home: one line, two actions, a few example chips that open their
 * preview. Examples stay one click away without selling over the work.
 */
function EmptyHome({
  templates,
  templatesError,
  uploading,
  onCreate,
  onUpload,
  onExample,
  onRetryTemplates,
}: {
  templates: TemplateSummary[];
  templatesError: string | null;
  uploading: boolean;
  onCreate: () => void;
  onUpload: () => void;
  onExample: (t: TemplateSummary) => void;
  onRetryTemplates: () => void;
}) {
  const list = Array.isArray(templates) ? templates : [];
  const chips = list.slice(0, EMPTY_CHIPS);
  const more = list.length - chips.length;
  return (
    <div data-testid="empty-home" className="pt-20 text-center">
      <p className="text-[13.5px] text-muted-foreground">
        No workspaces yet.{" "}
        <Link href="/examples" className="text-primary hover:underline">
          Open an example
        </Link>{" "}
        to see a finished run, or start with your own Verilog.
      </p>
      <div className="mt-5 flex items-center justify-center gap-2.5">
        <Button size="sm" className="h-8 px-3.5" onClick={onCreate}>
          <Plus className="h-4 w-4 mr-1" /> New workspace
        </Button>
        <Button
          variant="outline"
          size="sm"
          className="h-8 px-3.5"
          onClick={onUpload}
          disabled={uploading}
        >
          <Upload className="h-3.5 w-3.5 mr-1.5" /> {uploading ? "Uploading…" : "Upload Verilog"}
        </Button>
      </div>
      {chips.length > 0 ? (
        <div data-testid="example-chips" className="mt-12 flex flex-wrap items-center justify-center gap-2">
          {chips.map((t) => (
            <button
              key={t.id}
              type="button"
              data-testid={`example-chip-${t.id}`}
              onClick={() => onExample(t)}
              className="h-7 px-3 rounded-full border border-border text-[11.5px] font-mono text-muted-foreground hover:text-foreground hover:bg-surface-1"
            >
              {t.name}
            </button>
          ))}
          {more > 0 && (
            <Link
              href="/examples"
              className="h-7 px-3 inline-flex items-center rounded-full border border-border text-[11.5px] font-mono text-muted-foreground hover:text-foreground hover:bg-surface-1"
            >
              +{more} more
            </Link>
          )}
        </div>
      ) : templatesError ? (
        // Honest offline: say the gallery is unreachable, with a Retry —
        // never a silent gap. Cached templates always win above.
        <div data-testid="examples-unavailable" className="mt-12 text-[12px] text-muted-foreground">
          Couldn&rsquo;t reach the examples gallery.{" "}
          <button
            type="button"
            data-testid="retry-templates"
            onClick={onRetryTemplates}
            className="text-primary hover:underline"
          >
            Retry
          </button>
        </div>
      ) : null}
    </div>
  );
}
