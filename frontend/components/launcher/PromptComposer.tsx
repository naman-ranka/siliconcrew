"use client";

import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { ArrowRight, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";

export interface PromptComposerProps {
  /** Create the workspace and route into it. May reject; the text is kept.
   * Resolve "routed" once navigation has started: the composer then stays
   * busy so a held Enter or a second click cannot start a second workspace. */
  onStart: (prompt: string) => Promise<"routed" | void> | "routed" | void;
  /** Label of the model the new workspace will use (the catalog default),
   * when known — stated, not chosen here: the model is a per-chat setting. */
  modelLabel?: string | null;
  /** Shown under the box for a signed-out hosted visitor. */
  signInNote?: boolean;
}

/**
 * The launcher's front door: describe a block, start a workspace. Enter sends,
 * Shift+Enter breaks the line — the same keys as the chat composer it hands
 * the text to.
 */
export function PromptComposer({ onStart, modelLabel, signInNote }: PromptComposerProps) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ref = useRef<HTMLTextAreaElement>(null);

  // Grow with the text up to a cap, like the chat composer.
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = Math.min(Math.max(el.scrollHeight, 72), 240) + "px";
  }, [text]);

  const submit = async () => {
    const prompt = text.trim();
    if (!prompt || busy) return;
    setBusy(true);
    setError(null);
    try {
      // Routed: stay busy until this page unmounts. Anything else (a sign-in
      // hand-off the user may dismiss) frees the composer again.
      if ((await onStart(prompt)) !== "routed") setBusy(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't create the workspace.");
      setBusy(false);
    }
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void submit();
    }
  };

  return (
    <div data-testid="prompt-composer">
      <div className="rounded-lg border border-border bg-surface-1 focus-within:border-primary/50 transition-colors">
        <textarea
          ref={ref}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKeyDown}
          rows={3}
          autoFocus
          aria-label="Describe the block you want to build"
          placeholder="An 8-deep synchronous FIFO with full/empty flags, 100 MHz on sky130hd…"
          className="block w-full resize-none bg-transparent px-4 pt-3.5 pb-1 text-[14px] leading-relaxed outline-none placeholder:text-muted-foreground/50"
        />
        <div className="flex items-center gap-3 px-3 pb-3 pt-1">
          <span className="min-w-0 truncate text-[11.5px] text-muted-foreground/70">
            {modelLabel ? (
              <>
                Model: <span className="text-muted-foreground">{modelLabel}</span>
                <span className="hidden sm:inline"> · change it in the chat</span>
              </>
            ) : null}
          </span>
          <Button
            size="sm"
            className="ml-auto h-8 px-3.5 shrink-0"
            disabled={!text.trim() || busy}
            onClick={() => void submit()}
            data-testid="prompt-start"
          >
            {busy ? (
              <Loader2 className="h-3.5 w-3.5 mr-1.5 animate-spin" />
            ) : null}
            Start design
            {!busy && <ArrowRight className="h-3.5 w-3.5 ml-1.5" />}
          </Button>
        </div>
      </div>
      {signInNote && (
        <p className="mt-2 text-[11.5px] text-muted-foreground">
          You&apos;ll be asked to sign in first — the workspace is created right after.
        </p>
      )}
      {error && (
        <p role="alert" className="mt-2 text-[12.5px] text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}
