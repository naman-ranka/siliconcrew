"use client";

import { useEffect } from "react";
import { useStore, type CachedRunReport } from "@/lib/store";
import { makeArtifactKey } from "@/lib/artifactKeys";
import { DesignReportView } from "@/components/workbench/report/DesignReportView";
import { ResultView } from "@/components/workbench/report/ResultView";
import { ViewerError, ViewerSkeleton } from "./panels";

/**
 * v2 tab wrapper for the two report keys:
 *   `report`       → the design report (singleton, like `spec`)
 *   `report:<id>`  → one record's run report, for ANY run or record id
 * Both are computed on read by the backend. Data loads when the tab mounts
 * and on the user's Refresh; the design report also follows focus and runs
 * refreshes from the store. Nothing here polls (invariant 6).
 */
export function ReportArtifact({ recordId }: { recordId: string | null }) {
  return recordId ? <RunReportArtifact recordId={recordId} /> : <DesignReportArtifact />;
}

/** The design report — also the workspace's pinned Results home tab
 *  (Workbench passes it as ArtifactCenter's homeSlot). Always mounted there,
 *  so it revalidates with the store's design-report refreshes (activity
 *  events, focus, Refresh); it never polls. */
export function DesignReportArtifact() {
  const sessionId = useStore((s) => s.currentSession?.id ?? null);
  const slice = useStore((s) => s.designReport);
  const load = useStore((s) => s.loadDesignReport);

  useEffect(() => {
    if (sessionId) void load();
  }, [sessionId, load]);

  if (!slice.data) {
    if (slice.status === "error") {
      return <ViewerError title="Couldn't load the design report" detail={slice.error} onRetry={() => void load()} />;
    }
    return <ViewerSkeleton />;
  }
  return (
    <DesignReportView
      report={slice.data}
      onRefresh={() => void load()}
      busy={slice.status === "loading" || slice.status === "revalidating"}
      fetchedAt={slice.fetchedAt}
      error={slice.status === "error" ? slice.error : null}
    />
  );
}

function RunReportArtifact({ recordId }: { recordId: string }) {
  const sessionId = useStore((s) => s.currentSession?.id ?? null);
  const key = makeArtifactKey("report", recordId);
  const slice = useStore((s) => s.artifactCache[key]);
  const load = useStore((s) => s.loadRunReport);
  // The run row's status (sim/synth only): when it changes — e.g. the run
  // finishes, announced by the activity log — re-read the record once.
  const runStatus = useStore((s) => s.runs.find((r) => r.id === recordId)?.status ?? null);
  const synthJob = useStore((s) => s.synthJob);

  useEffect(() => {
    if (sessionId) void load(recordId);
  }, [sessionId, recordId, runStatus, load]);

  const data = (slice?.data ?? null) as CachedRunReport | null;
  if (!data) {
    if (slice?.status === "error") {
      return (
        <ViewerError
          title={`Couldn't load the report of ${recordId}`}
          detail={slice.error}
          onRetry={() => void load(recordId)}
        />
      );
    }
    return <ViewerSkeleton />;
  }

  // Last-known log tail for a running synth: fed only by activity events,
  // the user's Refresh or focus (never fetched here), with its provenance.
  const tail =
    data.result.status === "running" && synthJob?.runId === recordId && synthJob.lastLogLines?.length
      ? synthJob
      : null;

  return (
    <ResultView
      report={data}
      onRefresh={() => void load(recordId)}
      busy={slice?.status === "loading" || slice?.status === "revalidating"}
      fetchedAt={data.fetchedAt ?? null}
      error={slice?.status === "error" ? slice.error : null}
      live={
        tail ? (
          <div className="mt-3" data-testid="result-live-tail">
            <p className="mb-1 text-[10px] text-muted-foreground">
              <span className="uppercase tracking-wide">Last log lines</span>
              {tail.lastLogSource ? <span className="ml-1.5 font-mono">· {tail.lastLogSource}</span> : null}
            </p>
            <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded bg-surface-2 p-2 font-mono text-[11px] text-muted-foreground">
              {tail.lastLogLines!.join("\n")}
            </pre>
          </div>
        ) : null
      }
    />
  );
}
