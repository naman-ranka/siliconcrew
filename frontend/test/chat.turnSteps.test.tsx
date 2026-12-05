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
/** A finished call with real arguments and reply, so it maps to an artifact. */
const call = (id: string, name: string, args: Record<string, unknown>, content: string): ContentBlock => ({
  type: "tool",
  toolCall: { id, name, args } as never,
  result: { tool_call_id: id, status: "success", content } as never,
});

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

describe("the fold keeps evidence outside it", () => {
  const steps = [
    call("w1", "write_file", { filename: "fifo.v" }, "Wrote fifo.v"),
    call("s1", "run_simulation", {}, '{"status": "test_passed", "run_id": "sim_0001", "vcdPath": "sim_0001/dump.vcd"}'),
    call("w2", "write_file", { filename: "fifo.v" }, "Wrote fifo.v"),
  ];

  it("lists each distinct open target once, first-seen order, at most four", () => {
    expect(splitFinishedTurn(steps)!.openKeys).toEqual(["code:fifo.v", "wave:sim_0001"]);
    const many = ["a", "b", "c", "d", "e"].map((f) => call(f, "write_file", { filename: `${f}.v` }, "ok"));
    expect(splitFinishedTurn(many)!.openKeys).toEqual(["code:a.v", "code:b.v", "code:c.v", "code:d.v"]);
  });

  it("renders the open buttons beside the folded summary line", () => {
    cleanup();
    useStore.setState({
      currentSession: { id: "s1" } as never,
      runs: [],
      isStreaming: false,
      streamingMessage: null,
      chatError: null,
      messages: [USER, asst("a1", [...steps, text("Done.")])],
    } as never);
    render(<MessageList />);
    expect(screen.getByTestId("turn-steps")).toHaveAttribute("aria-expanded", "false");
    const opens = screen.getAllByTestId("tool-open-artifact");
    expect(opens.map((b) => b.textContent)).toEqual(["Open file", "Open waveform"]);
  });

  it("diff and status blocks inside the step range stay visible, after the summary line", () => {
    const blocks: ContentBlock[] = [
      tool("t1", "success"),
      { type: "status", content: "Switched to the fallback model." },
      text("between steps"),
      { type: "diff", content: "+++ b/fifo.v" },
      tool("t2", "success"),
      text("Done."),
    ];
    const s = splitFinishedTurn(blocks)!;
    expect(s.kept.map((b) => b.type)).toEqual(["status", "diff"]);
    expect(s.steps.map((b) => b.type)).toEqual(["tool", "text", "tool"]);

    cleanup();
    useStore.setState({
      currentSession: "s1",
      isStreaming: false,
      streamingMessage: null,
      chatError: null,
      messages: [USER, asst("a1", blocks)],
    } as never);
    render(<MessageList />);
    expect(screen.getByText("Switched to the fallback model.")).toBeInTheDocument();
    expect(screen.getByText("Changes in this turn")).toBeInTheDocument();
    expect(screen.queryByText("between steps")).toBeNull(); // prose between steps stays folded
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
