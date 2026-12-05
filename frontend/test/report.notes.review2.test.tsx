// Second adversarial review of PR 145: freshness markers on note chips (11)
// and the note's subtitle naming its real author (13).
import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";

vi.mock("@/lib/api", () => ({
  projectsApi: {}, sessionsApi: {}, chatApi: {},
  workspaceApi: { fetchRawObjectUrl: vi.fn(() => Promise.resolve("blob:x")) },
  workbenchApi: {},
}));

import { NoteCard, NoteMarkdown } from "@/components/workbench/report/NoteView";
import { clone } from "./support/reportFixtures";
import { AGENT_ROW_NOTE } from "./support/noteFixtures";
import type { ReportNote, ResolvedRef } from "@/types";

const now = Date.parse("2026-12-05T02:00:00Z");
const check = (freshness: "current" | "stale" | "unverified"): Record<string, ResolvedRef> => ({
  "synth_0001:check.timing": {
    type: "check", run_id: "synth_0001", id: "timing", label: "Timing", verdict: "pass",
    detail: "", freshness, available: true,
  },
});
const BODY = "Timing {{synth_0001:check.timing}}.";

describe("note chip freshness (review 2, finding 11)", () => {
  it("an unverified run is marked, like a stale one", () => {
    render(<NoteMarkdown body={BODY} resolved={check("unverified")} />);
    expect(screen.getByTestId("ref-unverified")).toBeInTheDocument();
    expect(screen.queryByTestId("ref-stale")).toBeNull();
  });

  it("evidence already stale or unverified at write is quietly historical", () => {
    render(
      <NoteMarkdown
        body={BODY}
        resolved={check("stale")}
        evidence={[{ ref: "synth_0001", state_at_write: "stale", state_now: "stale" }]}
      />,
    );
    expect(screen.getByTestId("ref-historical")).toBeInTheDocument();
    expect(screen.queryByTestId("ref-stale")).toBeNull();
  });

  it("evidence current at write and stale now still says stale", () => {
    render(
      <NoteMarkdown
        body={BODY}
        resolved={check("stale")}
        evidence={[{ ref: "synth_0001", state_at_write: "current", state_now: "stale" }]}
      />,
    );
    expect(screen.getByTestId("ref-stale")).toBeInTheDocument();
    expect(screen.queryByTestId("ref-historical")).toBeNull();
  });
});

describe("note subtitle names the real author (review 2, finding 13)", () => {
  const withAuthor = (author: ReportNote["author"]) => ({ ...clone(AGENT_ROW_NOTE), author });
  it.each([
    [{ actor: "agent", model: "m", surface: "chat" }, "written by the agent, not measured"],
    [{ actor: "user", model: null, surface: "ui" }, "your note, not measured"],
    [{ actor: "mcp", model: null, surface: "mcp" }, "written over MCP, not measured"],
    [{ actor: "unknown", model: null, surface: null }, "author unknown, not measured"],
    [{ actor: "unknown", model: null, surface: "template" }, "from the template, author unknown, not measured"],
  ] as [ReportNote["author"], string][])("%o", (author, text) => {
    render(<NoteCard note={withAuthor(author)} now={now} />);
    expect(screen.getByTestId("note-subtitle")).toHaveTextContent(text);
  });
});
