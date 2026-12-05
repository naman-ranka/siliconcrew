// One note grammar, two tokenizers: the backend's (src/reports/notes.py) and
// this renderer's remark plugin must find the same tokens in the same bodies,
// or a note can cite evidence its reader never sees (or show a chip the
// backend never validated). tests/fixtures_static/note_tokens.json is the
// shared contract; tests/test_reports_review_fixes_2.py runs the backend over
// the same file.
import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import fs from "fs";
import path from "path";
import { unified } from "unified";
import remarkParse from "remark-parse";
import remarkGfm from "remark-gfm";

vi.mock("@/lib/api", () => ({
  projectsApi: {}, sessionsApi: {}, chatApi: {},
  workspaceApi: { fetchRawObjectUrl: vi.fn(() => Promise.resolve("blob:x")) },
  workbenchApi: {},
}));

import { remarkReportTokens } from "@/components/workbench/report/noteTokens";
import { NoteMarkdown } from "@/components/workbench/report/NoteView";

type Case = { name: string; body: string; tokens: string[] };
const CASES: Case[] = JSON.parse(
  fs.readFileSync(path.resolve(__dirname, "../../tests/fixtures_static/note_tokens.json"), "utf8"),
);

function rendererTokens(body: string): string[] {
  const proc = unified().use(remarkParse).use(remarkGfm).use(remarkReportTokens);
  // react-markdown hands the plugin the source file, as here: tokens are read
  // from the source, so an escape keeps one literal.
  const tree: any = proc.runSync(proc.parse(body), body);
  const out: string[] = [];
  (function walk(n: any) {
    if (n.type === "reportRef" || n.type === "reportEmbed") out.push(n.data.hProperties.token);
    (n.children || []).forEach(walk);
  })(tree);
  return out;
}

describe("shared note token fixture", () => {
  it("has cases", () => {
    expect(CASES.length).toBeGreaterThan(20);
  });
  for (const c of CASES) {
    it(c.name, () => {
      expect(rendererTokens(c.body)).toEqual(c.tokens);
    });
  }

  it("the rendered note gets the source too: an escaped token stays literal", () => {
    render(<NoteMarkdown body={"area {\\{synth_0001:metric.area}}"} resolved={{}} />);
    expect(screen.queryByTestId("ref-unavailable")).toBeNull();
    expect(screen.getByTestId("note-body").textContent).toContain("{{synth_0001:metric.area}}");
  });

  it("an embed target is trimmed, and resolved by the trimmed text", () => {
    const resolved = { "plots/a.png": { type: "file", path: "plots/a.png", available: false } } as any;
    render(<NoteMarkdown body={"![[ plots/a.png ]]"} resolved={resolved} />);
    expect(screen.getByTestId("note-body").textContent).not.toContain("![[");
  });
});
