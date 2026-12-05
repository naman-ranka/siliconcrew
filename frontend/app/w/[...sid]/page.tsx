"use client";

import { Suspense } from "react";
import { useParams, useSearchParams } from "next/navigation";
import { Workbench } from "@/components/workbench/Workbench";
import { viewFromParam } from "@/lib/nav";

/**
 * `/w/[...sid]` — the workbench, addressed by URL (S1).
 *
 * Catch-all segment because session ids may contain `/` (project-scoped ids):
 * sessionId = the decoded segments re-joined with `/`. Query params:
 *   chat — thread id to open
 *   view — "agent" (prompt+view AgentShell, the default) | "ide"
 *
 * This page is a thin parser — Workbench itself follows the props.
 */

// Next hands segments through percent-encoded; decode each defensively (a
// malformed sequence falls back to the raw segment rather than crashing).
function decodeSegment(seg: string): string {
  try {
    return decodeURIComponent(seg);
  } catch {
    return seg;
  }
}

function WorkbenchRoute() {
  const params = useParams<{ sid: string | string[] }>();
  const search = useSearchParams();

  const raw = params?.sid;
  const segments = Array.isArray(raw) ? raw : raw ? [raw] : [];
  const sessionId = segments.map(decodeSegment).join("/");

  const chat = search?.get("chat") ?? null;
  // Absent or unrecognised → the default view (Agent). The URL is not
  // rewritten: a bare /w/{sid} means "the default view", as sessionUrl omits
  // a null view.
  const view = viewFromParam(search?.get("view"));

  return <Workbench sessionId={sessionId} threadId={chat} view={view} />;
}

export default function Page() {
  // useSearchParams requires a Suspense boundary for static prerendering.
  return (
    <Suspense fallback={null}>
      <WorkbenchRoute />
    </Suspense>
  );
}
