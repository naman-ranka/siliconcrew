"use client";

import { ChevronDown, ChevronUp, RefreshCw } from "lucide-react";
import { cn } from "@/lib/utils";
import { selectActivity, useStore } from "@/lib/store";
import { useSessionUi } from "@/lib/workbenchUiStore";
import { ActivityFeed } from "./ActivityFeed";

export interface BottomDockProps {
  className?: string;
}

/**
 * The bottom dock of the center column: the Activity feed (every actor's tool
 * calls, one event log). Collapsed it is a single h-8 bar; open it is h-56.
 * Collapsed state persists per session (workbenchUiStore); ⌘J toggles it and
 * revealActivity() opens it. Runs live in the left column (RunsSection).
 */
export function BottomDock({ className }: BottomDockProps) {
  const currentSession = useStore((s) => s.currentSession);
  const loadActivity = useStore((s) => s.loadActivity);
  const events = useStore(selectActivity);
  const sid = currentSession?.id ?? null;
  const { dockCollapsed, setDockCollapsed } = useSessionUi(sid);

  const anyRunning = events.some((e) => e.status === "running");
  const iconBtn =
    "rounded p-1 text-muted-foreground outline-none hover:bg-surface-2 hover:text-foreground focus-visible:ring-1 focus-visible:ring-primary/60";

  return (
    <div
      className={cn(
        "flex flex-col border-t border-border bg-surface-1",
        dockCollapsed ? "h-8" : "h-56",
        className
      )}
      data-testid="bottom-dock"
    >
      {/* Header bar (the whole dock when collapsed) */}
      <div className={cn("flex h-8 shrink-0 items-center px-1", !dockCollapsed && "border-b border-border")}>
        <button
          type="button"
          onClick={() => setDockCollapsed(!dockCollapsed)}
          className="relative flex h-8 items-center gap-1 px-2 text-xs text-foreground outline-none focus-visible:ring-1 focus-visible:ring-primary/60"
        >
          Activity
          <span className="text-[10px] text-muted-foreground">{events.length}</span>
        </button>
        {anyRunning ? (
          <span className="ml-1.5 flex items-center gap-1 rounded-full bg-status-running/10 px-1.5 py-px text-[10px] text-status-running animate-pulse-subtle">
            <span className="h-1.5 w-1.5 rounded-full bg-status-running" />
            running
          </span>
        ) : null}

        <div className="ml-auto flex items-center gap-0.5 pr-1">
          <button
            type="button"
            title="Refresh activity"
            aria-label="Refresh activity"
            onClick={() => void loadActivity()}
            className={iconBtn}
          >
            <RefreshCw className="h-3 w-3" />
          </button>
          <button
            type="button"
            title={dockCollapsed ? "Expand activity (⌘J)" : "Collapse activity (⌘J)"}
            aria-label={dockCollapsed ? "Expand dock" : "Collapse dock"}
            aria-expanded={!dockCollapsed}
            onClick={() => setDockCollapsed(!dockCollapsed)}
            className={iconBtn}
          >
            {dockCollapsed ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
          </button>
        </div>
      </div>

      {!dockCollapsed ? (
        <div className="min-h-0 flex-1 overflow-y-auto thin-scrollbar">
          <ActivityFeed />
        </div>
      ) : null}
    </div>
  );
}
