import { beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MessageList, WELCOME_CARDS, WORKSPACE_CARDS } from "@/components/chat/MessageList";
import { useStore } from "@/lib/store";

// E4 (onboarding wave): the four welcome cards are validated research
// artifacts — these tests pin their contract, not their styling.
describe("welcome cards", () => {
  beforeEach(() => {
    cleanup();
    useStore.setState({
      messages: [],
      isStreaming: false,
      currentSession: "welcome-test",
      manifest: null,
      files: [],
      runs: [],
    } as never);
  });

  it("ships exactly four cards with the locked labels", () => {
    expect(WELCOME_CARDS.map((c) => c.label)).toEqual([
      "Tour the tools",
      "Brief this workspace",
      "Design a FIFO",
      "Explain RTL to GDS",
    ]);
  });

  it("prompts are human-voice: non-empty, no em dashes, no method checklists", () => {
    for (const c of WELCOME_CARDS) {
      expect(c.prompt.length).toBeGreaterThan(80);
      expect(c.prompt).not.toContain("—"); // em dash
      expect(c.prompt).not.toMatch(/\(1\)|step 1|first,? call/i);
    }
  });

  it("the showcase card stops at simulation and asks before synthesis", () => {
    const fifo = WELCOME_CARDS.find((c) => c.label === "Design a FIFO")!;
    expect(fifo.prompt).toContain("passing simulation");
    expect(fifo.prompt).toMatch(/ask me/i);
    expect(fifo.prompt).toContain("cocotb");
    expect(fifo.prompt).toContain("SymbiYosys");
  });

  it("renders the tagline and sends the exact full prompt on click", () => {
    const sendMessage = vi.fn();
    useStore.setState({ sendMessage } as never);
    render(<MessageList />);
    expect(screen.getByText("What silicon will you design today?")).toBeTruthy();
    fireEvent.click(screen.getByTestId("welcome-card-tour-the-tools"));
    expect(sendMessage).toHaveBeenCalledWith(WELCOME_CARDS[0].prompt);
  });

  it("shows all four cards on the empty thread", () => {
    render(<MessageList />);
    for (const c of WELCOME_CARDS) {
      const id = `welcome-card-${c.label.toLowerCase().replace(/\s+/g, "-")}`;
      expect(screen.getByTestId(id)).toBeTruthy();
    }
  });

  it("prompts for a workspace with a design are human-voice too", () => {
    for (const c of WORKSPACE_CARDS) {
      expect(c.prompt.length).toBeGreaterThan(80);
      expect(c.prompt).not.toContain("—");
      expect(c.prompt).not.toMatch(/\(1\)|step 1|first,? call/i);
    }
  });
});

describe("agent panel empty state follows the workspace", () => {
  const id = (label: string) => `welcome-card-${label.toLowerCase().replace(/\s+/g, "-")}`;
  beforeEach(() => {
    cleanup();
    useStore.setState({ messages: [], isStreaming: false, currentSession: "ws-test", manifest: null, files: [], runs: [] } as never);
  });

  it("a truly empty workspace keeps the generic greeting", () => {
    render(<MessageList />);
    expect(screen.getByText("What silicon will you design today?")).toBeTruthy();
    expect(screen.getByTestId(id("Design a FIFO"))).toBeTruthy();
  });

  it("design files switch to workspace-aware copy: Brief kept, FIFO dropped", () => {
    useStore.setState({ files: [{ name: "uart_tx.v", path: "uart_tx.v", type: "verilog", size: 10, modified: "" }] } as never);
    render(<MessageList />);
    expect(screen.getByText("Ask about this design, or give it a task")).toBeTruthy();
    expect(screen.queryByText("What silicon will you design today?")).toBeNull();
    expect(screen.getByTestId(id("Brief this workspace"))).toBeTruthy();
    expect(screen.queryByTestId(id("Design a FIFO"))).toBeNull();
    for (const c of WORKSPACE_CARDS) expect(screen.getByTestId(id(c.label))).toBeTruthy();
  });

  it("runs alone also count as a design; a card sends its full prompt", () => {
    const sendMessage = vi.fn();
    useStore.setState({ runs: [{ id: "sim_0001" }], sendMessage } as never);
    render(<MessageList />);
    expect(screen.getByText("Ask about this design, or give it a task")).toBeTruthy();
    fireEvent.click(screen.getByTestId(id("Brief this workspace")));
    expect(sendMessage).toHaveBeenCalledWith(WELCOME_CARDS[1].prompt);
  });

  it("a non-design file (a stray yaml) doesn't count", () => {
    useStore.setState({ files: [{ name: "x.yaml", path: "x.yaml", type: "yaml", size: 1, modified: "" }] } as never);
    render(<MessageList />);
    expect(screen.getByText("What silicon will you design today?")).toBeTruthy();
  });
});
