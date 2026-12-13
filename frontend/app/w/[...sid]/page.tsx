"use client";

import { Suspense } from "react";
import { useParams, useSearchParams } from "next/navigation";
import { Workbench } from "@/components/workbench/Workbench";

/**
 * `/w/[...sid]` — the workbench, addressed by URL (S1).
 *
 * Catch-all segment because session ids may contain `/` (project-scoped ids):
 * sessionId = the decoded segments re-joined with `/`. Query params:
 *   chat — thread id to open (opens the agent panel on it)
 *   view — LEGACY: `view=agent` (two-posture era bookmarks) opens the agent
 *          panel once; the Workbench then drops the param from the URL.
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
  // One layout. Any `?view=` is legacy (see Workbench `legacyView`).
  const legacyView = search?.get("view") ?? null;

  return <Workbench sessionId={sessionId} threadId={chat} legacyView={legacyView} />;
}

export default function Page() {
  // useSearchParams requires a Suspense boundary for static prerendering.
  return (
    <Suspense fallback={null}>
      <WorkbenchRoute />
    </Suspense>
  );
}
