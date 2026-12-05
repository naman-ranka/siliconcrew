import { beforeEach, describe, expect, it } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MessageList as RawMessageList, splitFinishedTurn } from "@/components/chat/MessageList";
import { TooltipProvider } from "@/components/ui/tooltip";
import { useStore } from "@/lib/store";
import type { ContentBlock, Message } from "@/types";

const MessageList = () => (
  <TooltipProvider>
    <RawMessageList />
  </TooltipProvider>
);

const tool = (id: string, status?: string): ContentBlock => ({
  type: "tool",
  toolCall: { id, name: id === "t2" ? "run_simulation" : "write_file", args: {} } as never,
  ...(status ? { result: { tool_call_id: id, status, content: `${id} reply` } as never } : {}),
});
const text = (content: string): ContentBlock => ({ type: "text", content });

const USER: Message = { id: "u1", role: "user", content: "Build a FIFO", blocks: [] };
const asst = (id: string, blocks: ContentBlock[]): Message => ({ id, role: "assistant", content: "", blocks });

describe("splitFinishedTurn", () => {
  it("folds first tool call through last, keeping the lead-in and the conclusion out", () => {
    const s = splitFinishedTurn([text("intro"), tool("t1", "success"), text("mid"), tool("t2", "test_failed"), text("done")])!;
    expect(s.before).toEqual([text("intro")]);
    expect(s.steps.map((b) => (b.type === "tool" ? b.toolCall.id : b.content))).toEqual(["t1", "mid", "t2"]);
    expect(s.after).toEqual([text("done")]);
    expect(s.count).toBe(2);
    expect(s.failed).toBe(1);
  });
  it("counts the backend's other failure statuses (timeout, rejected, cancelled, denied) as failed", () => {
    // Mirrors classify_result_status (api.py): a run_cocotb that timed out is
    // an error in the activity log, so the fold must not call the turn green.
    for (const status of ["timeout", "rejected", "cancelled", "denied", "TIMEOUT"]) {
      expect(splitFinishedTurn([tool("t1", "success"), tool("t2", status)])!.failed).toBe(1);
    }
    expect(splitFinishedTurn([tool("t1", "test_passed"), tool("t2", "queued")])!.failed).toBe(0);
  });
  it("leaves a turn alone when it has no tools, or a call never got its result", () => {
    expect(splitFinishedTurn([text("just prose")])).toBeNull();
    expect(splitFinishedTurn([tool("t1", "success"), tool("t2")])).toBeNull();
  });
});

describe("chat transcript: a finished turn collapses its tool cards", () => {
  beforeEach(() => {
    cleanup();
    useStore.setState({ currentSession: "s1", isStreaming: false, streamingMessage: null, chatError: null } as never);
  });

  it("shows 'Ran N steps · M failed' that expands on click; the conclusion stays visible", () => {
    useStore.setState({
      messages: [USER, asst("a1", [tool("t1", "success"), tool("t2", "test_failed"), text("FIFO passes lint.")])],
    } as never);
    render(<MessageList />);
    const line = screen.getByTestId("turn-steps");
    expect(line).toHaveTextContent("Ran 2 steps · 1 failed");
    expect(line).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("Write File")).toBeNull();
    expect(screen.getByText("FIFO passes lint.")).toBeInTheDocument();
    fireEvent.click(line);
    expect(line).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("Write File")).toBeInTheDocument();
    expect(screen.getByText("Run Simulation")).toBeInTheDocument();
  });

  it("a timed-out step reads as failed on the summary line", () => {
    useStore.setState({
      messages: [USER, asst("a1", [tool("t1", "success"), tool("t2", "timeout"), text("Done.")])],
    } as never);
    render(<MessageList />);
    expect(screen.getByTestId("turn-steps")).toHaveTextContent("Ran 2 steps · 1 failed");
  });

  it("counts steps across the turn's consecutive assistant messages, singular for one", () => {
    useStore.setState({
      messages: [USER, asst("a1", [tool("t1", "success")]), asst("a2", [text("All good.")])],
    } as never);
    render(<MessageList />);
    expect(screen.getByTestId("turn-steps")).toHaveTextContent(/^Ran 1 step$/);
  });

  it("a streaming turn shows its cards as before (no collapse)", () => {
    useStore.setState({
      messages: [USER],
      isStreaming: true,
      streamingMessage: asst("s", [tool("t1", "success"), tool("t2")]),
    } as never);
    render(<MessageList />);
    expect(screen.queryByTestId("turn-steps")).toBeNull();
    expect(screen.getByText("Write File")).toBeInTheDocument();
    expect(screen.getByText("Run Simulation")).toBeInTheDocument();
  });
});
