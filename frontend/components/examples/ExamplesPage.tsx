"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { ArrowLeft, Sparkles } from "lucide-react";
import { useStore } from "@/lib/store";
import { useAuth } from "@/lib/auth";
import { takeAuthIntent } from "@/lib/authIntent";
import { DEFAULT_VIEW, openSession } from "@/lib/nav";
import { useWorkbenchUiStore } from "@/lib/workbenchUiStore";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { TemplatePreview } from "@/components/launcher/TemplatePreview";
import type { TemplateSummary } from "@/types";

/**
 * `/examples` — the finished example designs as one scannable table, moved
 * off the launcher (review P1-6). Every value comes straight from the
 * template summary the gallery already serves (name, top module, platform,
 * file and run counts, the bundle's own first highlight); nothing is parsed
 * out of prose and no column is invented. A row opens the existing preview
 * slide-over, whose Fork action is unchanged.
 */
export function ExamplesPage() {
  const router = useRouter();
  const { templates, templatesError, templatesLoading, loadTemplates, forkTemplate } = useStore();
  const { status: authStatus } = useAuth();
  const [selected, setSelected] = useState<TemplateSummary | null>(null);
  const [replayError, setReplayError] = useState<string | null>(null);
  // "Loaded at least once" — before the first answer an empty list means
  // "not asked yet", not "no examples".
  const [attempted, setAttempted] = useState(false);

  // Templates are PUBLIC (no auth gate): load on mount. SWR: the store keeps
  // the last good list across a failed refresh.
  useEffect(() => {
    let live = true;
    void Promise.resolve(loadTemplates()).finally(() => {
      if (live) setAttempted(true);
    });
    return () => {
      live = false;
    };
  }, [loadTemplates]);

  // Same route-in as the launcher: the session's stored shell, else the
  // default view (Agent).
  const openForked = (sessionId: string) => {
    const view = useWorkbenchUiStore.getState().perSession[sessionId]?.shell ?? DEFAULT_VIEW;
    openSession(router, sessionId, { chat: null, view });
  };

  const fork = async (templateId: string) => {
    const sessionId = await forkTemplate(templateId);
    openForked(sessionId);
  };

  // A signed-out Fork stashes a "fork" intent and signs in. WorkOS returns to
  // `/` (the launcher replays it there); Google/GIS signs in with no
  // navigation, so this page replays its own kind on the status transition.
  useEffect(() => {
    if (authStatus !== "signed_in") return;
    const intent = takeAuthIntent("fork");
    if (!intent || intent.kind !== "fork") return;
    void (async () => {
      try {
        const sessionId = await useStore.getState().forkTemplate(intent.templateId);
        openSession(router, sessionId, { chat: null, view: DEFAULT_VIEW });
      } catch (e) {
        setReplayError(e instanceof Error ? e.message : "Couldn't fork the example.");
      }
    })();
  }, [authStatus, router]);

  const list = Array.isArray(templates) ? templates : [];
  const loading = list.length === 0 && !templatesError && (templatesLoading || !attempted);

  return (
    <main
      data-testid="examples-page"
      className="h-screen w-screen overflow-hidden flex bg-surface-0 text-foreground"
    >
      <div className="flex-1 min-w-0 flex flex-col">
        <header className="flex items-center gap-3 border-b border-border px-5 h-14 shrink-0">
          <Button
            variant="ghost"
            size="icon"
            className="h-8 w-8"
            aria-label="Back to workspaces"
            title="Back to workspaces"
            data-testid="examples-back"
            onClick={() => router.push("/")}
          >
            <ArrowLeft className="h-4 w-4" />
          </Button>
          <Sparkles className="h-4 w-4 text-muted-foreground" />
          <h1 className="text-[15px] font-semibold">Examples</h1>
        </header>

        {replayError && (
          <div
            role="alert"
            className="mx-5 mt-3 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-[12.5px]"
          >
            {replayError}
          </div>
        )}

        <div className="flex-1 overflow-y-auto px-6 py-8">
          <div className="max-w-[1080px] mx-auto">
            <p className="mb-4 text-[13px] text-muted-foreground">
              {list.length > 0 ? `${list.length} finished designs. ` : "Finished designs. "}
              Open one to see what&apos;s inside, or fork it into a workspace of your own.
            </p>

            {list.length > 0 ? (
              <div className="rounded-lg border border-border overflow-x-auto">
                <table data-testid="examples-table" className="w-full text-[12.5px]">
                  <thead>
                    <tr className="border-b border-border text-left text-[10.5px] uppercase tracking-wider text-muted-foreground">
                      <th className="px-4 py-2.5 font-semibold">Design</th>
                      <th className="px-3 py-2.5 font-semibold">Top module</th>
                      <th className="px-3 py-2.5 font-semibold">Platform</th>
                      <th className="px-3 py-2.5 font-semibold text-right">Files</th>
                      <th className="px-3 py-2.5 font-semibold text-right">Runs</th>
                      <th className="px-4 py-2.5 font-semibold">Highlight</th>
                    </tr>
                  </thead>
                  <tbody>
                    {list.map((t) => {
                      const on = selected?.id === t.id;
                      const highlight = t.highlights?.[0] ?? null;
                      return (
                        <tr
                          key={t.id}
                          data-testid={`example-row-${t.id}`}
                          aria-current={on ? "true" : undefined}
                          onClick={() => setSelected(t)}
                          className={cn(
                            "border-b border-border/60 last:border-b-0 cursor-pointer align-top",
                            on ? "bg-primary/10" : "hover:bg-surface-2/60"
                          )}
                        >
                          <td className="px-4 py-2.5 max-w-[280px]">
                            {/* The row is clickable; the name is the keyboard target. */}
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                setSelected(t);
                              }}
                              className="text-left font-medium text-foreground hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded-sm"
                            >
                              {t.name}
                            </button>
                          </td>
                          <td className="px-3 py-2.5 font-mono text-[12px] text-foreground/80">
                            {t.top_module || <span className="text-muted-foreground/50">—</span>}
                          </td>
                          <td className="px-3 py-2.5 text-foreground/80">
                            {t.platform || <span className="text-muted-foreground/50">—</span>}
                          </td>
                          <td className="px-3 py-2.5 text-right tabular-nums text-foreground/80">
                            {t.file_count}
                          </td>
                          <td className="px-3 py-2.5 text-right tabular-nums text-foreground/80">
                            {t.run_count}
                          </td>
                          <td className="px-4 py-2.5 max-w-[360px] text-muted-foreground">
                            {highlight ? (
                              <span className="line-clamp-2" title={highlight}>
                                {highlight}
                              </span>
                            ) : (
                              <span className="text-muted-foreground/50">—</span>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : templatesError ? (
              // Honest offline: an unreachable gallery says so with a Retry —
              // never a silent empty table. Cached templates always win above.
              <div
                data-testid="examples-unavailable"
                className="rounded-lg border border-dashed border-border/70 py-8 px-4 text-center"
              >
                <p className="text-[12.5px] text-muted-foreground">
                  Couldn&rsquo;t reach the examples gallery.
                </p>
                <Button
                  variant="outline"
                  size="sm"
                  className="mt-3"
                  data-testid="retry-templates"
                  onClick={() => void loadTemplates()}
                >
                  Retry
                </Button>
              </div>
            ) : loading ? (
              <div data-testid="examples-loading" className="space-y-2">
                {[0, 1, 2, 3, 4].map((i) => (
                  <Skeleton key={i} className="h-9 w-full rounded-md" />
                ))}
              </div>
            ) : (
              <p data-testid="examples-empty" className="text-[12.5px] text-muted-foreground">
                No examples are installed on this server.
              </p>
            )}
          </div>
        </div>
      </div>

      {selected && (
        <TemplatePreview template={selected} onClose={() => setSelected(null)} onFork={fork} />
      )}
    </main>
  );
}
