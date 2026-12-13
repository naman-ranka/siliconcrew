"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import {
  Activity,
  AlertCircle,
  ChevronDown,
  ChevronRight,
  ChevronsDownUp,
  CircuitBoard,
  Crown,
  File as FileIcon,
  FileCode2,
  FileText,
  FlaskConical,
  Folder,
  FolderOpen,
  Layers,
  Loader2,
  Plus,
  RefreshCw,
  Upload,
} from "lucide-react";

import { useStore } from "@/lib/store";
import { useSessionUi } from "@/lib/workbenchUiStore";
import { useWorkbenchUiStore } from "@/lib/workbenchUiStore";
import { openArtifact, artifactKeyForFile } from "@/lib/openArtifact";
import {
  dirPrefixesForPath,
  flattenTree,
  isInternalFile,
  isSimTopFile,
  isSynthTopFile,
  runIdForDirEntry,
  validateNewFilePath,
  type FlatNode,
} from "@/lib/fileTree";
import { statusDotClass } from "./runStatus";
import { cn } from "@/lib/utils";
import { Skeleton } from "@/components/ui/skeleton";
import { IconTooltip } from "@/components/ui/tooltip";
import type { DesignManifest, DirEntry, FileRole } from "@/types";

const ROW_H = 26;
const INDENT = 12;

// Role badge palette — mirrors the old FileTree.tsx language: RTL anchors on
// info-blue, TB on the primary tint; FORMAL rides the TB tint (both are
// verification, not design); SDC/INC/OTHER stay neutral. Status tokens are
// reserved for runs so the file list reads calm.
const ROLE_LABEL: Record<FileRole, string> = {
  rtl: "RTL",
  tb: "TB",
  sdc: "SDC",
  include: "INC",
  formal: "FORMAL",
  other: "OTHER",
};

const ROLE_BADGE: Record<FileRole, string> = {
  rtl: "bg-info/12 text-info border-info/25",
  tb: "bg-primary/12 text-primary border-primary/25",
  sdc: "bg-surface-3 text-foreground/70 border-border",
  include: "bg-surface-3 text-muted-foreground border-border",
  formal: "bg-primary/12 text-primary border-primary/25",
  other: "bg-surface-3 text-muted-foreground border-border",
};

function fileIconFor(name: string) {
  const lower = name.toLowerCase();
  if (/\.(v|sv)$/.test(lower)) return <FileCode2 className="h-3.5 w-3.5" />;
  if (/\.(yaml|yml|md)$/.test(lower)) return <FileText className="h-3.5 w-3.5" />;
  if (lower.endsWith(".vcd")) return <Activity className="h-3.5 w-3.5" />;
  if (lower.endsWith(".gds")) return <Layers className="h-3.5 w-3.5" />;
  if (lower.endsWith(".svg")) return <CircuitBoard className="h-3.5 w-3.5" />;
  return <FileIcon className="h-3.5 w-3.5" />;
}

function roleForRootFile(name: string, manifest: DesignManifest | null): FileRole | null {
  return manifest?.files.find((f) => f.name === name)?.role ?? null;
}

/** True only for drags actually carrying files — text/link drags are ignored. */
function dragHasFiles(e: React.DragEvent): boolean {
  const types = e.dataTransfer?.types;
  return !!types && Array.from(types).includes("Files");
}

/** Small header icon button (h-8 header, compact density). */
function HeaderButton({
  label,
  onClick,
  disabled,
  children,
}: {
  label: string;
  onClick: () => void;
  disabled?: boolean;
  children: React.ReactNode;
}) {
  return (
    <IconTooltip label={label}>
      <button
        type="button"
        aria-label={label}
        disabled={disabled}
        onClick={onClick}
        className={cn(
          "inline-flex h-5 w-5 items-center justify-center rounded text-muted-foreground outline-none",
          "hover:bg-surface-2 hover:text-foreground focus-visible:ring-2 focus-visible:ring-primary/60",
          "disabled:opacity-40 disabled:pointer-events-none transition-colors duration-fast ease-swift"
        )}
      >
        {children}
      </button>
    </IconTooltip>
  );
}

/**
 * Inline "New file" row (header + button / dir context menu → this). The path
 * may contain slashes (`rtl/alu.v`) — folders exist implicitly with their
 * first file, git-style. Creates via the SAME save path the CodeViewer uses
 * (store.saveCodeFile → PUT /code/{path}), then refreshes the affected dir
 * slices and opens the new file in a code tab.
 */
function NewFileRow({ prefix }: { prefix: string }) {
  const setNewFilePrefix = useWorkbenchUiStore((s) => s.setNewFilePrefix);
  const newFileKind = useWorkbenchUiStore((s) => s.newFileKind);
  const currentSession = useStore((s) => s.currentSession);
  const saveCodeFile = useStore((s) => s.saveCodeFile);
  const invalidateDirs = useStore((s) => s.invalidateDirs);
  const pushToast = useStore((s) => s.pushToast);
  const isFolder = newFileKind === "folder";

  const [value, setValue] = useState(prefix ? `${prefix}/` : "");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  const close = () => setNewFilePrefix(null);

  const submit = async () => {
    if (busy) return;
    const path = value.trim().replace(/\/+$/, "");
    const err = validateNewFilePath(path);
    if (err) {
      setError(err);
      return;
    }
    setBusy(true);
    try {
      if (isFolder) {
        // Folders exist through their first file (git-style; the workspace
        // tarball has no empty dirs). `.gitkeep` is the standard marker — and
        // dotfiles are hidden in the tree, so the user just sees the folder.
        await saveCodeFile(`${path}/.gitkeep`, "");
        invalidateDirs(dirPrefixesForPath(`${path}/.gitkeep`));
        pushToast({ kind: "success", title: "Folder created", detail: path });
      } else {
        await saveCodeFile(path, "");
        invalidateDirs(dirPrefixesForPath(path));
        if (currentSession) openArtifact(currentSession.id, `code:${path}`);
        pushToast({ kind: "success", title: "File created", detail: path });
      }
      close();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  };

  return (
    <div className="border-b border-border px-2 py-1.5">
      <div className="flex items-center gap-1.5">
        {busy ? (
          <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-muted-foreground" aria-hidden />
        ) : (
          <FileIcon className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden />
        )}
        <input
          ref={inputRef}
          type="text"
          aria-label={isFolder ? "New folder path" : "New file path"}
          placeholder={isFolder ? "path/to/folder" : "path/to/file.v"}
          value={value}
          disabled={busy}
          onChange={(e) => {
            setValue(e.target.value);
            setError(null);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              void submit();
            } else if (e.key === "Escape") {
              e.preventDefault();
              e.stopPropagation();
              close();
            }
          }}
          onBlur={() => {
            // Abandoning an untouched (or in-flight) input closes it quietly.
            if (!busy && value.trim() === (prefix ? `${prefix}/` : "")) close();
          }}
          className={cn(
            "h-6 w-full min-w-0 rounded border bg-surface-2 px-1.5 font-mono text-xs outline-none",
            "placeholder:text-muted-foreground focus-visible:ring-1 focus-visible:ring-primary/60",
            error ? "border-status-fail/60" : "border-border"
          )}
        />
      </div>
      {error && <div className="mt-0.5 pl-5 text-[10px] text-status-fail">{error}</div>}
    </div>
  );
}

/**
 * v2 FileExplorer — the left-rail workspace tree. Lazy dirs via the store's
 * SWR dirCache, virtualized rows (@tanstack/react-virtual), manifest role
 * badges + top-module markers on root files, run-status dots on run dirs,
 * right-click context menu, "New file" (header + / folder right-click), and
 * full keyboard navigation.
 */
export function FileExplorer() {
  const currentSession = useStore((s) => s.currentSession);
  const manifest = useStore((s) => s.manifest);
  const runs = useStore((s) => s.runs);
  const dirCache = useStore((s) => s.dirCache);
  const loadDir = useStore((s) => s.loadDir);
  const invalidateDirs = useStore((s) => s.invalidateDirs);
  const uploadFiles = useStore((s) => s.uploadFiles);
  const pushToast = useStore((s) => s.pushToast);
  const setContextMenu = useWorkbenchUiStore((s) => s.setContextMenu);
  const newFilePrefix = useWorkbenchUiStore((s) => s.newFilePrefix);
  const uploadRequestDir = useWorkbenchUiStore((s) => s.uploadRequestDir);
  const requestUpload = useWorkbenchUiStore((s) => s.requestUpload);
  const setNewFilePrefix = useWorkbenchUiStore((s) => s.setNewFilePrefix);

  const sessionId = currentSession?.id ?? null;
  const { expandedDirs, activeTab, toggleDir } = useSessionUi(sessionId);
  const showInternalFiles = useWorkbenchUiStore((s) => s.showInternalFiles);
  const setShowInternalFiles = useWorkbenchUiStore((s) => s.setShowInternalFiles);

  // The platform's own root files (event log, manifest.json, report notes)
  // stay out of the tree unless the user asks; a manifest-listed file never
  // hides. The count is what the toggle row reports.
  const { rows, internalCount } = useMemo(() => {
    const listed = new Set((manifest?.files ?? []).map((f) => f.path));
    const internal = (e: DirEntry) => isInternalFile(e, listed);
    const internalCount = (dirCache[""]?.entries ?? []).filter(internal).length;
    const rows = flattenTree(dirCache, expandedDirs, showInternalFiles ? undefined : internal);
    return { rows, internalCount };
  }, [dirCache, expandedDirs, showInternalFiles, manifest]);

  const scrollRef = useRef<HTMLDivElement>(null);
  const rowEls = useRef(new Map<number, HTMLDivElement>());
  const [focusedIndex, setFocusedIndex] = useState(0);
  const focusIdx = rows.length === 0 ? 0 : Math.min(focusedIndex, rows.length - 1);

  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => ROW_H,
    overscan: 12,
  });

  // Kick the root load once per session; also hydrate any persisted expanded
  // dirs whose slices aren't cached yet (they render as loading markers).
  useEffect(() => {
    if (!sessionId) return;
    if (!dirCache[""]) void loadDir("");
    for (const dir of expandedDirs) {
      if (!dirCache[dir]) void loadDir(dir);
    }
  }, [sessionId, dirCache, expandedDirs, loadDir]);

  const refresh = useCallback(() => {
    invalidateDirs(["", ...expandedDirs]);
  }, [invalidateDirs, expandedDirs]);

  // Only toggleDir exists on the UI store — collapse-all iterates it (each
  // call flips an expanded dir off).
  const collapseAll = useCallback(() => {
    for (const dir of expandedDirs) toggleDir(dir);
  }, [expandedDirs, toggleDir]);

  // ── Upload ──────────────────────────────────────────────────────────────
  // Filenames are basenamed server-side, but the TARGET DIRECTORY is the
  // caller's: the header button and a drop both mean the workspace root, while
  // "Upload files here…" on a folder's context menu means that folder. One
  // hidden input serves all three, so the pending target is held in a ref and
  // set immediately before the picker opens. No progress bar: the multipart
  // POST reports no progress, so in-flight state is an honest count, never a
  // percentage.
  const fileInputRef = useRef<HTMLInputElement>(null);
  const pendingUploadDir = useRef("");
  const [uploadCount, setUploadCount] = useState(0);
  const [dragActive, setDragActive] = useState(false);
  const uploading = uploadCount > 0;
  const canAcceptDrop = !!sessionId && !uploading;

  const startUpload = useCallback(
    async (files: File[], dir = "") => {
      if (!sessionId || files.length === 0) return;
      setUploadCount(files.length);
      try {
        // store.uploadFiles owns the success toast, the manifest and the
        // workspace refresh — don't duplicate any of it here.
        await uploadFiles(files, dir);
      } catch (e) {
        pushToast({
          kind: "error",
          title: "Upload failed",
          detail: e instanceof Error ? e.message : String(e),
        });
      } finally {
        setUploadCount(0);
      }
    },
    [sessionId, uploadFiles, pushToast]
  );

  // "Upload files here…" (folder context menu) routes through the UI store so
  // the menu doesn't need its own file input. Clearing the slot immediately
  // makes it a one-shot request: re-picking the same folder fires again, and a
  // stale value can never re-open the picker on a later render.
  useEffect(() => {
    if (uploadRequestDir == null) return;
    requestUpload(null);
    if (!sessionId || uploading) return;
    pendingUploadDir.current = uploadRequestDir;
    fileInputRef.current?.click();
  }, [uploadRequestDir, requestUpload, sessionId, uploading]);

  const onDragEnter = useCallback(
    (e: React.DragEvent) => {
      if (!dragHasFiles(e)) return;
      e.preventDefault();
      if (canAcceptDrop) setDragActive(true);
    },
    [canAcceptDrop]
  );

  const onDragOver = useCallback(
    (e: React.DragEvent) => {
      if (!dragHasFiles(e)) return;
      // Always preventDefault on a file drag, even when we can't accept it —
      // otherwise the drop falls through to the document and the browser
      // navigates away to the dropped file.
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = canAcceptDrop ? "copy" : "none";
    },
    [canAcceptDrop]
  );

  // dragenter/dragleave also fire crossing child rows: only a leave that
  // actually exits the container clears the overlay. A depth counter would
  // desync the first time a drag leaves the window without a matching leave.
  const onDragLeave = useCallback((e: React.DragEvent) => {
    if (e.currentTarget.contains(e.relatedTarget as Node | null)) return;
    setDragActive(false);
  }, []);

  const onDrop = useCallback(
    (e: React.DragEvent) => {
      if (!dragHasFiles(e)) return;
      e.preventDefault();
      setDragActive(false);
      if (!canAcceptDrop) return;

      // Chrome puts directories in `files` too, and the backend would write
      // each one as a zero-byte file named after the folder. Say plainly that
      // folders aren't supported rather than uploading junk.
      //
      // Align against the FILE items only: `items` also carries string items
      // (text/plain, text/uri-list — common when the drag came from a web page
      // rather than the OS file manager) while `files` never does, so indexing
      // `items` directly would shift the two lists apart and silently discard
      // a file the user meant to upload.
      const fileItems = Array.from(e.dataTransfer.items ?? []).filter((it) => it.kind === "file");
      const dropped = Array.from(e.dataTransfer.files);
      const isDir = (i: number) => !!fileItems[i]?.webkitGetAsEntry?.()?.isDirectory;
      const folders = fileItems.filter((_it, i) => isDir(i)).length;
      const files = folders ? dropped.filter((_f, i) => !isDir(i)) : dropped;
      if (folders) {
        pushToast({
          kind: "info",
          title: `Skipped ${folders} folder(s)`,
          detail: "Folders aren't supported — drop the files themselves.",
        });
      }
      void startUpload(files);
    },
    [canAcceptDrop, startUpload, pushToast]
  );

  // The tree is the app's only drop target, so a near-miss — the panel header,
  // the artifact center, the chat rail — otherwise falls through to the
  // document and the browser navigates the tab to file:///…, tearing down the
  // workbench. Swallow file drops everywhere else; this listener does nothing
  // to drops the tree itself already handled (they preventDefault first).
  useEffect(() => {
    const swallow = (e: DragEvent) => {
      if (e.defaultPrevented) return;
      if (!Array.from(e.dataTransfer?.types ?? []).includes("Files")) return;
      e.preventDefault();
    };
    window.addEventListener("dragover", swallow);
    window.addEventListener("drop", swallow);
    return () => {
      window.removeEventListener("dragover", swallow);
      window.removeEventListener("drop", swallow);
    };
  }, []);

  const openNode = useCallback(
    (node: FlatNode) => {
      if (!sessionId) return;
      openArtifact(sessionId, artifactKeyForFile(node.entry.path));
    },
    [sessionId]
  );

  const toggleNode = useCallback(
    (node: FlatNode) => {
      const path = node.entry.path;
      toggleDir(path);
      // Expanding an uncached dir fetches it (loadDir no-ops when populated).
      if (!node.expanded) void loadDir(path);
    },
    [toggleDir, loadDir]
  );

  const moveFocus = useCallback(
    (index: number) => {
      const next = Math.max(0, Math.min(index, rows.length - 1));
      setFocusedIndex(next);
      virtualizer.scrollToIndex(next);
      // Roving tabindex: focus the row element once it's rendered.
      requestAnimationFrame(() => rowEls.current.get(next)?.focus());
    },
    [rows.length, virtualizer]
  );

  const onKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      if (rows.length === 0) return;
      const node = rows[focusIdx];
      switch (e.key) {
        case "ArrowDown":
          e.preventDefault();
          moveFocus(focusIdx + 1);
          break;
        case "ArrowUp":
          e.preventDefault();
          moveFocus(focusIdx - 1);
          break;
        case "ArrowRight":
          e.preventDefault();
          if (node?.entry.kind === "dir") {
            if (!node.expanded) toggleNode(node);
            else moveFocus(focusIdx + 1); // enter the open dir
          }
          break;
        case "ArrowLeft": {
          e.preventDefault();
          if (!node) break;
          if (node.entry.kind === "dir" && node.expanded) {
            toggleNode(node);
            break;
          }
          // Jump to the parent row (nearest prior row one level shallower).
          for (let i = focusIdx - 1; i >= 0; i--) {
            if (rows[i].depth < node.depth) {
              moveFocus(i);
              break;
            }
          }
          break;
        }
        case "Enter":
          e.preventDefault();
          if (!node) break;
          if (node.entry.kind === "dir") toggleNode(node);
          else openNode(node);
          break;
      }
    },
    [rows, focusIdx, moveFocus, toggleNode, openNode]
  );

  const rootSlice = dirCache[""];
  const rootLoading = !rootSlice || (rootSlice.status === "loading" && rootSlice.entries.length === 0);
  const rootError = rootSlice?.status === "error" && rootSlice.entries.length === 0;
  const rootEmpty =
    !!rootSlice &&
    (rootSlice.status === "ready" || rootSlice.status === "revalidating") &&
    rootSlice.entries.length === 0;

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* Header */}
      <div className="flex h-8 shrink-0 items-center justify-between gap-1 border-b border-border px-2">
        <span className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
          Explorer
        </span>
        <div className="flex items-center gap-0.5">
          <HeaderButton
            label="New file"
            onClick={() => setNewFilePrefix("")}
            disabled={!sessionId}
          >
            <Plus className="h-3 w-3" />
          </HeaderButton>
          <HeaderButton
            label="Upload files to workspace root"
            onClick={() => {
              pendingUploadDir.current = "";
              fileInputRef.current?.click();
            }}
            disabled={!sessionId || uploading}
          >
            {uploading ? (
              <Loader2 className="h-3 w-3 animate-spin" />
            ) : (
              <Upload className="h-3 w-3" />
            )}
          </HeaderButton>
          <input
            ref={fileInputRef}
            type="file"
            multiple
            aria-label="Upload files to workspace root"
            className="hidden"
            onChange={(e) => {
              const files = Array.from(e.target.files ?? []);
              // Clear the input so re-picking the same file fires change again.
              e.target.value = "";
              // Read AND reset the target: a later picker opened by any other
              // path must not inherit this one's directory.
              const dir = pendingUploadDir.current;
              pendingUploadDir.current = "";
              void startUpload(files, dir);
            }}
          />
          <HeaderButton label="Refresh" onClick={refresh} disabled={!sessionId}>
            <RefreshCw className="h-3 w-3" />
          </HeaderButton>
          <HeaderButton
            label="Collapse all"
            onClick={collapseAll}
            disabled={expandedDirs.length === 0}
          >
            <ChevronsDownUp className="h-3 w-3" />
          </HeaderButton>
        </div>
      </div>

      {/* Inline "New file" input — keyed so a new prefix resets the draft. */}
      {newFilePrefix != null && <NewFileRow key={newFilePrefix} prefix={newFilePrefix} />}

      {/* Upload in flight — a count, not a percentage (see startUpload). */}
      {uploading && (
        <div
          role="status"
          className="flex items-center gap-1.5 border-b border-border px-2 py-1.5 text-xs text-muted-foreground"
        >
          <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin" aria-hidden="true" />
          <span className="truncate">Uploading {uploadCount} file(s)…</span>
        </div>
      )}

      {/* Body — also the drop target for uploads. */}
      <div
        className={cn(
          "relative flex min-h-0 flex-1 flex-col",
          dragActive && "ring-2 ring-inset ring-primary/60"
        )}
        onDragEnter={onDragEnter}
        onDragOver={onDragOver}
        onDragLeave={onDragLeave}
        onDrop={onDrop}
      >
        <div
          ref={scrollRef}
          role="tree"
          aria-label="Workspace files"
          tabIndex={0}
          onKeyDown={onKeyDown}
          onContextMenu={(e) => {
            // Empty-space right-click (rows stopPropagation) → workspace menu.
            e.preventDefault();
            setContextMenu({ x: e.clientX, y: e.clientY, path: "", kind: "empty" });
          }}
          className="thin-scrollbar relative flex-1 overflow-y-auto overflow-x-hidden py-1 outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-primary/40"
        >
          {rootLoading ? (
            <div aria-hidden="true">
              {Array.from({ length: 8 }).map((_, i) => (
                <div key={i} className="flex h-[26px] items-center gap-2 px-2">
                  <Skeleton className="h-3.5 w-3.5 shrink-0 rounded" />
                  <Skeleton className="h-3" style={{ width: `${72 - (i % 4) * 12}%` }} />
                </div>
              ))}
            </div>
          ) : rootError ? (
            <div className="flex h-[26px] items-center gap-2 px-2 text-xs text-muted-foreground">
              <AlertCircle className="h-3.5 w-3.5 shrink-0 text-status-fail" />
              <span className="truncate">Couldn’t load files.</span>
              <button
                type="button"
                onClick={() => void loadDir("", { revalidate: true })}
                className="shrink-0 rounded px-1 text-primary outline-none hover:underline focus-visible:ring-2 focus-visible:ring-primary/60"
              >
                Retry
              </button>
            </div>
          ) : rootEmpty ? (
            <div className="px-3 py-6 text-center text-xs text-muted-foreground">
              No files yet — ask the assistant to scaffold a design.
              <div className="mt-1 text-[11px]">
                Or drop files here to upload them into the workspace root.
              </div>
            </div>
          ) : (
            <div className="relative w-full" style={{ height: virtualizer.getTotalSize() }}>
              {virtualizer.getVirtualItems().map((vi) => {
                const node = rows[vi.index];
                if (!node) return null;
                const { entry } = node;
                const isDir = entry.kind === "dir";
                const runId = isDir ? runIdForDirEntry(entry) : null;
                const run = runId ? runs.find((r) => r.id === runId) : undefined;
                const role = !isDir && node.depth === 0 ? roleForRootFile(entry.name, manifest) : null;
                const synthTop = !isDir && node.depth === 0 && isSynthTopFile(entry.name, manifest);
                const simTop = !isDir && node.depth === 0 && isSimTopFile(entry.name, manifest);
                const active = !isDir && activeTab != null && artifactKeyForFile(entry.path) === activeTab;
                const focused = vi.index === focusIdx;

                return (
                  <div
                    key={entry.path || vi.index}
                    ref={(el) => {
                      if (el) rowEls.current.set(vi.index, el);
                      else rowEls.current.delete(vi.index);
                    }}
                    role="treeitem"
                    aria-level={node.depth + 1}
                    aria-expanded={isDir ? node.expanded : undefined}
                    aria-selected={active || undefined}
                    tabIndex={focused ? 0 : -1}
                    title={entry.path}
                    style={{
                      height: ROW_H,
                      transform: `translateY(${vi.start}px)`,
                      paddingLeft: 8 + node.depth * INDENT,
                    }}
                    className={cn(
                      "absolute left-0 top-0 flex w-full cursor-pointer select-none items-center gap-1.5 pr-2 outline-none",
                      "transition-colors duration-fast ease-swift",
                      active ? "bg-primary/10 text-foreground" : "hover:bg-surface-2",
                      "focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary/60"
                    )}
                    onClick={() => {
                      setFocusedIndex(vi.index);
                      if (isDir) toggleNode(node);
                      else openNode(node);
                    }}
                    onContextMenu={(e) => {
                      e.preventDefault();
                      e.stopPropagation(); // keep the body's empty-space menu from overriding
                      setFocusedIndex(vi.index);
                      setContextMenu({
                        x: e.clientX,
                        y: e.clientY,
                        path: entry.path,
                        kind: isDir ? "dir" : "file",
                      });
                    }}
                  >
                    {/* Left accent for the active file. */}
                    {active && (
                      <span
                        aria-hidden="true"
                        className="absolute left-0 top-1/2 h-4 w-0.5 -translate-y-1/2 rounded-full bg-primary"
                      />
                    )}

                    {isDir ? (
                      <>
                        <span className="shrink-0 text-muted-foreground" aria-hidden="true">
                          {node.loading ? (
                            <Loader2 className="h-3 w-3 animate-spin" />
                          ) : node.expanded ? (
                            <ChevronDown className="h-3 w-3" />
                          ) : (
                            <ChevronRight className="h-3 w-3" />
                          )}
                        </span>
                        <span className="shrink-0 text-muted-foreground">
                          {node.expanded ? (
                            <FolderOpen className="h-3.5 w-3.5" />
                          ) : (
                            <Folder className="h-3.5 w-3.5" />
                          )}
                        </span>
                        <span className="min-w-0 truncate font-mono text-xs">{entry.name}</span>
                        {runId && (
                          <span
                            aria-hidden="true"
                            title={run ? `${runId}: ${run.status}` : runId}
                            className={cn(
                              "ml-0.5 h-1.5 w-1.5 shrink-0 rounded-full",
                              statusDotClass(run?.status)
                            )}
                          />
                        )}
                      </>
                    ) : (
                      <>
                        {/* Files have no chevron — keep the 12px gutter aligned. */}
                        <span className="w-3 shrink-0" aria-hidden="true" />
                        <span
                          className={cn(
                            "shrink-0",
                            active ? "text-primary" : "text-muted-foreground"
                          )}
                        >
                          {fileIconFor(entry.name)}
                        </span>
                        <span className={cn("min-w-0 truncate font-mono text-xs", active && "font-medium")}>
                          {entry.name}
                        </span>
                        {synthTop && (
                          <span
                            className="shrink-0 inline-flex"
                            role="img"
                            aria-label="synth top"
                            title="synth top"
                          >
                            <Crown className="h-3 w-3 text-info" />
                          </span>
                        )}
                        {simTop && (
                          <span
                            className="shrink-0 inline-flex"
                            role="img"
                            aria-label="sim top"
                            title="sim top"
                          >
                            <FlaskConical className="h-3 w-3 text-primary" />
                          </span>
                        )}
                        {role && (
                          <span
                            className={cn(
                              "ml-auto inline-flex shrink-0 items-center justify-center rounded border px-1.5 py-0.5 text-[9px] font-semibold leading-none tracking-wide",
                              ROLE_BADGE[role]
                            )}
                          >
                            {ROLE_LABEL[role]}
                          </span>
                        )}
                      </>
                    )}
                  </div>
                );
              })}
            </div>
          )}
          {!rootLoading && !rootError && internalCount > 0 && (
            <div className="flex h-[26px] items-center gap-1 px-2 text-[11px] text-muted-foreground">
              {showInternalFiles ? (
                <button
                  type="button"
                  data-testid="explorer-internal-toggle"
                  onClick={() => setShowInternalFiles(false)}
                  className="rounded px-0.5 outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-primary/60"
                >
                  Hide internal files
                </button>
              ) : (
                <>
                  <span>
                    {internalCount} internal file{internalCount === 1 ? "" : "s"} hidden ·
                  </span>
                  <button
                    type="button"
                    data-testid="explorer-internal-toggle"
                    title="The platform's own files: event log, manifest.json, report notes"
                    onClick={() => setShowInternalFiles(true)}
                    className="rounded px-0.5 text-primary outline-none hover:underline focus-visible:ring-2 focus-visible:ring-primary/60"
                  >
                    show
                  </button>
                </>
              )}
            </div>
          )}
        </div>

        {dragActive && (
          <div
            role="status"
            className="pointer-events-none absolute inset-0 flex items-center justify-center bg-primary/5 px-3 text-center text-xs font-medium text-primary"
          >
            Drop to upload into the workspace root
          </div>
        )}
      </div>

      {/* Footer: the design's two anchors, always visible. */}
      <div className="flex h-7 shrink-0 items-center gap-2 overflow-hidden border-t border-border px-2 font-mono text-[10px] text-muted-foreground">
        {manifest ? (
          <>
            <span className="flex min-w-0 items-center gap-1" title="Top module used for synthesis">
              <Crown className="h-3 w-3 shrink-0 text-info" />
              <span className="truncate text-foreground/80">{manifest.synthTop || "—"}</span>
            </span>
            <span className="flex min-w-0 items-center gap-1" title="Testbench top used for simulation">
              <FlaskConical className="h-3 w-3 shrink-0 text-primary" />
              <span className="truncate text-foreground/80">{manifest.simTop || "—"}</span>
            </span>
          </>
        ) : (
          <>
            <Skeleton className="h-3 w-20" />
            <Skeleton className="h-3 w-20" />
          </>
        )}
      </div>
    </div>
  );
}
