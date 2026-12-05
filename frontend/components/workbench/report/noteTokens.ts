// The note body grammar (plans/report-redesign.md, "The agent's layer"):
//   {{<record id>:metric.<id>}}  {{<record id>:check.<id>}}   → live chips
//   ![[<record id>:metrics|checks|findings]]  ![[<workspace path>]] → embeds
// Only this strict grammar matches, and never inside code spans or fences:
// `{{8{a[7]}}, a}` is Verilog and stays literal. The remark plugin below works
// on the parsed Markdown tree, so code (inlineCode / code nodes) is skipped by
// construction rather than by a regex guessing where backticks are.

const RECORD = "[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}";
const ITEM = "[A-Za-z0-9_][A-Za-z0-9_.-]*";

/** `{{rec:metric.id}}` / `{{rec:check.id}}`; group 1 = key without braces. */
export const REF_RE = new RegExp(`\\{\\{(${RECORD}:(?:metric|check)\\.${ITEM})\\}\\}`, "g");
/** `![[…]]`; group 1 = key without brackets. */
export const EMBED_RE = /!\[\[([^[\]\n]{1,300})\]\]/g;

const BLOCK_EMBED_RE = new RegExp(`^${RECORD}:(metrics|checks|findings)$`);

export type NoteToken = { kind: "ref" | "embed"; key: string };

/** Is this embed key a record block (vs a workspace path)? */
export function embedBlockKind(key: string): "metrics" | "checks" | "findings" | null {
  const m = BLOCK_EMBED_RE.exec(key);
  return m ? (m[1] as "metrics" | "checks" | "findings") : null;
}

/** Split one text run into literal text and tokens, in order. */
export function splitTokens(text: string): (string | NoteToken)[] {
  const hits: { start: number; end: number; tok: NoteToken }[] = [];
  for (const m of Array.from(text.matchAll(REF_RE))) {
    hits.push({ start: m.index!, end: m.index! + m[0].length, tok: { kind: "ref", key: m[1] } });
  }
  for (const m of Array.from(text.matchAll(EMBED_RE))) {
    hits.push({ start: m.index!, end: m.index! + m[0].length, tok: { kind: "embed", key: m[1].trim() } });
  }
  hits.sort((a, b) => a.start - b.start);
  const out: (string | NoteToken)[] = [];
  let at = 0;
  for (const h of hits) {
    if (h.start < at) continue; // overlapping match: first one wins
    if (h.start > at) out.push(text.slice(at, h.start));
    out.push(h.tok);
    at = h.end;
  }
  if (at < text.length) out.push(text.slice(at));
  return out;
}

// --- remark plugin -----------------------------------------------------------
// mdast nodes are typed loosely here on purpose: the plugin touches only
// `type`, `value`, `children` and `data.hName/hProperties`.
/* eslint-disable @typescript-eslint/no-explicit-any */

const SKIP = new Set(["code", "inlineCode", "html", "math", "inlineMath"]);

function tokenNode(tok: NoteToken, block: boolean): any {
  const hName = tok.kind === "ref" ? "report-ref" : block ? "report-embed" : "report-embed-inline";
  return {
    type: tok.kind === "ref" ? "reportRef" : "reportEmbed",
    data: { hName, hProperties: { token: tok.key } },
    children: [],
  };
}

function transform(node: any): void {
  if (!node || !Array.isArray(node.children)) return;
  const next: any[] = [];
  for (const child of node.children) {
    if (SKIP.has(child.type)) {
      next.push(child);
      continue;
    }
    if (child.type === "text" && typeof child.value === "string") {
      const parts = splitTokens(child.value);
      if (parts.length === 1 && typeof parts[0] === "string") {
        next.push(child);
        continue;
      }
      for (const p of parts) next.push(typeof p === "string" ? { type: "text", value: p } : tokenNode(p, false));
      continue;
    }
    transform(child);
    next.push(child);
  }
  node.children = next;
  // A paragraph that is only embeds (and whitespace) becomes the embeds
  // themselves, as blocks: a <div> inside a <p> is invalid HTML.
  node.children = node.children.flatMap((c: any) => {
    if (c.type !== "paragraph") return [c];
    const kids = c.children as any[];
    const embeds = kids.filter((k) => k.type === "reportEmbed");
    const rest = kids.filter((k) => k.type !== "reportEmbed");
    if (embeds.length === 0 || rest.some((k) => !(k.type === "text" && !k.value.trim()) && k.type !== "break")) return [c];
    return embeds.map((e) => ({ ...e, data: { ...e.data, hName: "report-embed" } }));
  });
}

/** remark plugin: replaces tokens outside code with report-ref / report-embed
 *  elements that the note renderer maps to live chips and blocks. */
export function remarkReportTokens() {
  return (tree: any) => {
    transform(tree);
  };
}

/** Every token in a body, outside code — for the editor's own checks. */
export function tokensOutsideCode(markdown: string): NoteToken[] {
  // Strip fences and inline code spans, then scan. (The renderer itself uses
  // the parsed tree; this is a lightweight mirror for editor hints only.)
  const noFences = markdown.replace(/^(```|~~~)[^\n]*\n[\s\S]*?^\1[^\n]*$/gm, "");
  const noSpans = noFences.replace(/(`+)[\s\S]*?\1/g, "");
  return splitTokens(noSpans).filter((p): p is NoteToken => typeof p !== "string");
}
