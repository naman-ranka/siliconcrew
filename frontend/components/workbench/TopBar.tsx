"use client";

import { useState } from "react";
import { CircuitBoard, Github, MessageSquare, Search } from "lucide-react";
import { useStore } from "@/lib/store";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import { IconTooltip } from "@/components/ui/tooltip";
import { useSessionUi, useWorkbenchUiStore } from "@/lib/workbenchUiStore";
import { cn } from "@/lib/utils";
import { COMMANDS, runCommand, type CommandId } from "@/lib/commands";
import { Breadcrumb } from "./Breadcrumb";
import { ThemeToggle } from "./ThemeToggle";
import { LivePill } from "./LivePill";
import { ProfileMenu, REPO_URL } from "./ProfileMenu";
import { McpModal } from "./McpModal";

/** The three flow commands the top bar offers directly (manifest defaults,
 *  same path as the palette); labels and keys come from COMMANDS. */
const TOP_COMMANDS: CommandId[] = ["lint", "sim", "synth"];

/**
 * v2 top chrome — one compact 40px strip: brand · breadcrumb (Home › block ›
 * chat) · the single honest status pill, then (right) Lint / Simulate /
 * Synthesize, the command palette, the agent panel toggle, repo, theme, and
 * the profile menu. Prop-less by design: it reads the stores itself
 * so Workbench stays a pure layout shell. The MCP handoff modal is owned here
 * and opened from the profile menu.
 */
export function TopBar() {
  const setPaletteOpen = useWorkbenchUiStore((s) => s.setPaletteOpen);
  const sessionId = useStore((s) => s.currentSession?.id ?? null);
  const isStreaming = useStore((s) => s.isStreaming);
  const { chatOpen, setChatOpen } = useSessionUi(sessionId);
  const [mcpOpen, setMcpOpen] = useState(false);
  // A turn is streaming but the panel is closed: say so on the button that
  // opens it (the only place the user would otherwise not see it).
  const agentLive = isStreaming && !chatOpen;

  return (
    <header
      data-testid="wb-topbar"
      className="flex h-10 shrink-0 items-center gap-2 border-b border-border bg-surface-1 px-3"
    >
      {/* Brand */}
      <div className="flex items-center gap-2">
        <div className="rounded bg-primary/15 p-1">
          <CircuitBoard className="h-3.5 w-3.5 text-primary" aria-hidden />
        </div>
        <span className="hidden text-sm font-medium sm:inline" data-testid="wb-brand">
          SiliconCrew
        </span>
      </div>

      <Separator orientation="vertical" className="h-5" />

      <Breadcrumb />
      <LivePill />

      {/* Right cluster */}
      <div className="ml-auto flex items-center gap-1">
        {TOP_COMMANDS.map((id) => (
          <Button
            key={id}
            variant="ghost"
            size="sm"
            className="h-7 gap-1.5 px-2 text-xs text-muted-foreground hover:text-foreground"
            disabled={!sessionId}
            onClick={() => void runCommand(id)}
            title={`${COMMANDS[id].label} with the manifest's settings (${COMMANDS[id].keys})`}
            data-testid={`topbar-${id}`}
          >
            <span className="hidden md:inline">{COMMANDS[id].label}</span>
            <span className="md:hidden">{COMMANDS[id].label.slice(0, 1)}</span>
            <Kbd>{COMMANDS[id].keys}</Kbd>
          </Button>
        ))}

        <Separator orientation="vertical" className="mx-1 h-5" />

        <Button
          variant="ghost"
          size="sm"
          className="h-7 gap-1.5 px-2 text-xs text-muted-foreground hover:text-foreground"
          onClick={() => setPaletteOpen(true)}
          aria-label="Open command palette"
          data-testid="topbar-commands"
        >
          <Search className="h-3.5 w-3.5" aria-hidden />
          <span className="hidden sm:inline">Commands</span>
          <Kbd>⌘K</Kbd>
        </Button>

        <Button
          variant="ghost"
          size="sm"
          className={cn(
            "relative h-7 gap-1.5 px-2 text-xs",
            chatOpen ? "bg-primary/10 text-primary hover:text-primary" : "text-muted-foreground hover:text-foreground"
          )}
          onClick={() => setChatOpen(!chatOpen)}
          disabled={!sessionId}
          aria-pressed={chatOpen}
          aria-label={agentLive ? "Agent (working)" : "Agent"}
          title={agentLive ? "The agent is working — open the panel (⌘I)" : "Toggle the agent panel (⌘I)"}
          data-testid="topbar-agent"
        >
          <MessageSquare className="h-3.5 w-3.5" aria-hidden />
          <span className="hidden sm:inline">Agent</span>
          <Kbd>⌘I</Kbd>
          {agentLive && (
            <span
              data-testid="topbar-agent-live"
              aria-hidden
              className="absolute right-0.5 top-0.5 h-1.5 w-1.5 rounded-full bg-primary animate-pulse-subtle"
            />
          )}
        </Button>

        <IconTooltip label="Open-source repo">
          <a
            href={REPO_URL}
            target="_blank"
            rel="noreferrer"
            aria-label="Open-source repo"
            className="flex h-7 w-7 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          >
            <Github className="h-3.5 w-3.5" aria-hidden />
          </a>
        </IconTooltip>

        <ThemeToggle />

        <Separator orientation="vertical" className="h-5" />

        <ProfileMenu onConnectMcp={() => setMcpOpen(true)} />
      </div>

      <McpModal open={mcpOpen} onOpenChange={setMcpOpen} />
    </header>
  );
}

function Kbd({ children }: { children: React.ReactNode }) {
  return (
    <kbd className="rounded border border-border bg-surface-2 px-1 py-px font-mono text-[10px] text-muted-foreground">
      {children}
    </kbd>
  );
}
