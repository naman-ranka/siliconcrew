import { describe, it, expect, beforeEach, vi } from "vitest";
import { render, screen, within, fireEvent, waitFor } from "@testing-library/react";

vi.mock("@/lib/api", () => ({
  projectsApi: {}, sessionsApi: {}, chatApi: {},
  workspaceApi: { fetchRawObjectUrl: vi.fn(() => Promise.resolve("blob:plot")) },
  workbenchApi: { invokeTool: vi.fn(), getDesignReport: vi.fn(), getActivity: vi.fn() },
}));

import { useStore } from "@/lib/store";
import { workbenchApi } from "@/lib/api";
import { DesignReportView } from "@/components/workbench/report/DesignReportView";
import { NoteCard, NoteMarkdown } from "@/components/workbench/report/NoteView";
import { NoteEditor } from "@/components/workbench/report/NoteEditor";
import { splitTokens, tokensOutsideCode } from "@/components/workbench/report/noteTokens";
import { placeNotes } from "@/components/workbench/report/ReportNotes";
import { noteRefusal } from "@/lib/reportNotes";
import { clone } from "./support/reportFixtures";
import SPI from "./support/spiDesignReport.json";
import { AGENT_ROW_NOTE, AGENT_SUMMARY, ALL_NOTES, USER_NOTE, USER_SUMMARY } from "./support/noteFixtures";
import type { DesignReport } from "@/types";

const SESSION = { id: "s1", name: "s1", model_name: "x", project_id: null, created_at: null, updated_at: null, total_tokens: 0, total_cost: 0 };
const spi = (notes = ALL_NOTES) => ({ ...clone(SPI as unknown as DesignReport), notes: clone(notes) });
const now = Date.parse("2026-12-05T01:35:00Z");

beforeEach(() => {
  vi.clearAllMocks();
  (URL as any).revokeObjectURL ??= () => {};
  useStore.setState({
    currentSession: SESSION as any, artifactCache: {}, runs: [],
    designReport: { status: "ready", data: spi(), error: null, fetchedAt: 1 },
  });
});

describe("token grammar", () => {
  it("splits only the strict grammar", () => {
    expect(splitTokens("a {{synth_0001:metric.area}} b ![[x:metrics]] c")).toEqual([
      "a ", { kind: "ref", key: "synth_0001:metric.area" }, " b ", { kind: "embed", key: "x:metrics" }, " c",
    ]);
    expect(splitTokens("assign y = {{8{a[7]}}, a};")).toEqual(["assign y = {{8{a[7]}}, a};"]);
    expect(splitTokens("{{synth_0001:power}}")).toEqual(["{{synth_0001:power}}"]);
  });

  it("never matches inside code spans or fences", () => {
    const body = "live {{s:metric.a}}, literal `{{s:metric.a}}`\n\n```verilog\nassign y = {{s:metric.a}};\n```\n";
    expect(tokensOutsideCode(body)).toEqual([{ kind: "ref", key: "s:metric.a" }]);
    const resolved = { "s:metric.a": { type: "metric", run_id: "s", id: "a", label: "A", value: 1, unit: "", freshness: "current", available: true } } as any;
    const { container } = render(<NoteMarkdown body={body} resolved={resolved} />);
    expect(screen.getAllByTestId("ref-metric")).toHaveLength(1);
    const codes = Array.from(container.querySelectorAll("code")).map((c) => c.textContent);
    expect(codes).toContain("{{s:metric.a}}");
    expect(codes.some((c) => c?.includes("assign y = {{s:metric.a}};"))).toBe(true);
  });

  it("Verilog concatenation in a fence stays literal", () => {
    const { container } = render(<NoteMarkdown body={"```\nassign w = {{8{a[7]}}, a};\n```"} resolved={{}} />);
    expect(container.querySelector("pre")!.textContent).toContain("{{8{a[7]}}, a}");
    expect(screen.queryByTestId("ref-unresolved")).toBeNull();
  });
});

describe("NoteView", () => {
  it("chips and embeds render from `resolved`: value + unit, run link, stale marker, verdict mark", () => {
    render(<NoteCard note={clone(AGENT_SUMMARY)} now={now} />);
    const metric = screen.getByTestId("ref-metric");
    expect(metric).toHaveTextContent("+7.930");
    expect(within(metric).getByRole("button", { name: "synth_0001" })).toBeInTheDocument();
    expect(within(metric).getByTestId("ref-stale")).toBeInTheDocument();
    const check = screen.getByTestId("ref-check");
    expect(check.querySelector("[data-verdict]")!.getAttribute("data-verdict")).toBe("pass");
    expect(check).toHaveTextContent("Gate sim");
    const block = screen.getByTestId("embed-metrics");
    expect(within(block).getByTestId("report-metrics")).toBeInTheDocument();
    expect(block).toHaveTextContent("1,578");
    // A block embed is not wrapped in a <p>.
    expect(block.closest("p")).toBeNull();
  });

  it("an image embed loads through the authed workspace file helper; unavailable evidence says so", async () => {
    const note = clone(USER_NOTE);
    // Mid-sentence it is a file link; on its own line, the image itself.
    render(<NoteCard note={note} now={now} />);
    expect(screen.getByTestId("embed-file")).toHaveTextContent("sim_runs/sim_0001/plot.png");
    note.key = "q2";
    note.body = "The plot:\n\n![[sim_runs/sim_0001/plot.png]]\n\nOld area {{synth_0000:metric.area}}.";
    render(<NoteCard note={note} now={now} />);
    const img = await screen.findByRole("img");
    expect(img.getAttribute("src")).toBe("blob:plot");
    for (const u of screen.getAllByTestId("ref-unavailable")) expect(u).toHaveTextContent("evidence unavailable");
  });

  it("an outdated note keeps its content and says why, in a muted banner", () => {
    render(<NoteCard note={clone(AGENT_ROW_NOTE)} now={now} />);
    expect(screen.getByTestId("note-outdated")).toHaveTextContent("Outdated: synth_0001.sta_0001 went stale (spi_master.v changed)");
    expect(screen.getByTestId("note-body")).toHaveTextContent("Hold margin");
  });

  it("attributes the agent (with model) and the user differently; kind and no-evidence tags", () => {
    render(
      <>
        <NoteCard note={clone(AGENT_SUMMARY)} now={now} />
        <NoteCard note={clone(USER_SUMMARY)} now={now} />
      </>
    );
    const [agent, user] = screen.getAllByTestId("note-author");
    expect(agent).toHaveTextContent("Agent · claude-opus-5-5");
    expect(user).toHaveTextContent("You");
    expect(screen.getAllByTestId("note-kind").map((e) => e.textContent)).toEqual(["Summary", "Summary"]);
    expect(screen.getAllByTestId("note-no-evidence")).toHaveLength(1);
  });

  it("an XSS attempt in a body is inert", () => {
    const note = clone(USER_SUMMARY);
    note.body =
      '<img src=x onerror="window.__pwned=1"> <script>window.__pwned=2</script>\n\n[click](javascript:window.__pwned=3)\n\n![x](https://evil.example/x.png)';
    const { container } = render(<NoteCard note={note} now={now} />);
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("[onerror]")).toBeNull();
    const a = container.querySelector("a");
    expect(a?.getAttribute("href") ?? "").not.toMatch(/javascript:/i);
    expect((window as any).__pwned).toBeUndefined();
  });
});

describe("notes in the design report", () => {
  it("the agent's summary leads the report above Checks; the user's sits with it", () => {
    render(<DesignReportView report={spi()} onRefresh={() => {}} busy={false} fetchedAt={now} error={null} />);
    const lead = screen.getByTestId("report-lead-notes");
    const checks = screen.getByTestId("report-checks");
    expect(lead.compareDocumentPosition(checks) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(lead).getByTestId("note-agent-summary")).toBeInTheDocument();
    expect(within(lead).getByTestId("note-user-summary")).toBeInTheDocument();
    // Anchored note sits under its row; the rest in Notes.
    expect(within(screen.getByTestId("report-check-timing")).getByTestId("note-agent-timing-analysis")).toBeInTheDocument();
    expect(within(screen.getByTestId("report-notes")).getByTestId("note-user-question-1")).toBeInTheDocument();
  });

  it("no overall status element even when the note says 'At risk'", () => {
    const { container } = render(<DesignReportView report={spi()} onRefresh={() => {}} busy={false} fetchedAt={now} error={null} />);
    expect(screen.getByText("At risk.")).toBeInTheDocument();
    // Verdict marks only inside check rows or a note's own reference chips/blocks.
    for (const m of Array.from(container.querySelectorAll("[data-verdict]"))) {
      expect(m.closest('[data-testid^="report-check-"], [data-testid^="report-spec-"], [data-testid^="note-"]')).not.toBeNull();
    }
    expect(container.querySelector('[data-testid="report-verdict"], [data-testid="session-status"]')).toBeNull();
    const header = screen.getByTestId("report-design-meta").parentElement!;
    expect(header).not.toHaveTextContent(/risk/i);
  });

  it("the user can edit and remove only their own notes", () => {
    render(<DesignReportView report={spi()} onRefresh={() => {}} busy={false} fetchedAt={now} error={null} />);
    const agent = screen.getByTestId("note-agent-summary");
    expect(within(agent).queryByRole("button", { name: "Edit" })).toBeNull();
    expect(within(agent).queryByRole("button", { name: "Remove" })).toBeNull();
    const mine = screen.getByTestId("note-user-summary");
    expect(within(mine).getByRole("button", { name: "Edit" })).toBeInTheDocument();
    expect(within(mine).getByRole("button", { name: "Remove" })).toBeInTheDocument();
  });

  it("tolerates a backend without notes: no notes UI at all", () => {
    const r = clone(SPI as unknown as DesignReport);
    render(<DesignReportView report={r} onRefresh={() => {}} busy={false} fetchedAt={now} error={null} />);
    expect(screen.queryByTestId("report-notes")).toBeNull();
    expect(screen.queryByTestId("report-lead-notes")).toBeNull();
  });

  it("placement: record anchor without a row goes under the record; path:line goes to Notes", () => {
    const r = spi([]);
    const a = { ...clone(USER_NOTE), key: "a", anchor: "lint-6d3174d2" };
    const b = { ...clone(USER_NOTE), key: "b", anchor: "spi_master.v:42" };
    const c = { ...clone(USER_NOTE), key: "c", anchor: "synth_0001" };
    const p = placeNotes([a, b, c], r);
    expect(p.byRecord.get("lint-6d3174d2")?.map((n) => n.key)).toEqual(["a"]);
    expect(p.rest.map((n) => n.key)).toEqual(["b"]);
    expect(Array.from(p.byRow.values()).flat().map((n) => n.key)).toEqual(["c"]);
  });
});

describe("note editor", () => {
  it("saves through /invoke and shows the backend's refusal inline", async () => {
    (workbenchApi.invokeTool as any).mockResolvedValue({
      ok: true, tool: "write_report_note",
      result: "Error: unknown reference {{synth_0009:metric.area}}: no such record",
    });
    const done = vi.fn();
    render(<NoteEditor report={spi()} onDone={done} />);
    fireEvent.change(screen.getByLabelText("Note body"), { target: { value: "see {{synth_0009:metric.area}}" } });
    fireEvent.click(screen.getByRole("button", { name: "Save note" }));
    const err = await screen.findByTestId("note-editor-error");
    expect(err).toHaveTextContent("{{synth_0009:metric.area}}");
    expect(done).not.toHaveBeenCalled();
    expect(workbenchApi.invokeTool).toHaveBeenCalledWith("s1", "write_report_note", {
      key: expect.stringMatching(/^analysis-/), kind: "analysis", body: "see {{synth_0009:metric.area}}",
    });
  });

  it("a thrown refusal (HTTP error) is shown too; success reloads the design report", async () => {
    (workbenchApi.invokeTool as any).mockRejectedValueOnce(new Error("risk notes must reference a record"));
    const done = vi.fn();
    render(<NoteEditor report={spi()} onDone={done} anchor="sim_0001:check.sim.rtl" initialKind="risk" />);
    fireEvent.change(screen.getByLabelText("Note body"), { target: { value: "flaky" } });
    fireEvent.click(screen.getByRole("button", { name: "Save note" }));
    expect(await screen.findByTestId("note-editor-error")).toHaveTextContent("risk notes must reference a record");

    (workbenchApi.invokeTool as any).mockResolvedValueOnce({ ok: true, tool: "write_report_note", result: "Note risk-x saved." });
    (workbenchApi.getDesignReport as any).mockResolvedValue(spi());
    fireEvent.click(screen.getByRole("button", { name: "Save note" }));
    await waitFor(() => expect(done).toHaveBeenCalled());
    expect((workbenchApi.invokeTool as any).mock.calls[1][2]).toMatchObject({ kind: "risk", anchor: "sim_0001:check.sim.rtl" });
    expect(workbenchApi.getDesignReport).toHaveBeenCalled();
  });

  it("insert reference lists today's rows and metrics", () => {
    render(<NoteEditor report={spi()} onDone={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Insert reference" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Worst slack · synth_0001" }));
    expect((screen.getByLabelText("Note body") as HTMLTextAreaElement).value).toBe("{{synth_0001:metric.worst_slack}}");
  });

  it("refusal detection", () => {
    expect(noteRefusal("Note summary saved.")).toBeNull();
    expect(noteRefusal("Error: bad token")).toBe("Error: bad token");
    expect(noteRefusal({ status: "error", error: "bad" })).toBe("bad");
  });
});
