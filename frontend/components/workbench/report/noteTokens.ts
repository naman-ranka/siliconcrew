// The note body grammar (plans/report-redesign.md, "The agent's layer"):
//   {{<record id>:metric.<id>}}  {{<record id>:check.<id>}}   → live chips
//   ![[<record id>:metrics|checks|findings]]  ![[<workspace path>]] → embeds
// Only this strict grammar matches, and never inside code spans or fences:
// `{{8{a[7]}}, a}` is Verilog and stays literal. The remark plugin below works
// on the parsed Markdown tree, so code (inlineCode / code nodes) is skipped by
// construction rather than by a regex guessing where backticks are.
//
// ONE grammar with the backend (src/reports/notes.py): tokens are matched in
// the note's SOURCE text (so an escape, `{\{` or `!\[[`, or an entity keeps a
// token literal on both sides), code / HTML are skipped, embed targets are
// trimmed, and ids are bounded the same. tests/fixtures_static/note_tokens.json
// pins it: both test suites run their tokenizer over it.

const RECORD = "[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}";
const ITEM = "[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}";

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

type Hit = { start: number; end: number; raw: string; tok: NoteToken };

function findTokens(text: string): Hit[] {
  const hits: Hit[] = [];
  for (const m of Array.from(text.matchAll(REF_RE))) {
    hits.push({ start: m.index!, end: m.index! + m[0].length, raw: m[0], tok: { kind: "ref", key: m[1] } });
  }
  for (const m of Array.from(text.matchAll(EMBED_RE))) {
    const key = m[1].trim();
    if (!key) continue;
    hits.push({ start: m.index!, end: m.index! + m[0].length, raw: m[0], tok: { kind: "embed", key } });
  }
  hits.sort((a, b) => a.start - b.start);
  const kept: Hit[] = [];
  let at = 0;
  for (const h of hits) {
    if (h.start < at) continue; // overlapping match: first one wins
    kept.push(h);
    at = h.end;
  }
  return kept;
}

/** Split one text run into literal text and tokens, in order. */
export function splitTokens(text: string): (string | NoteToken)[] {
  const out: (string | NoteToken)[] = [];
  let at = 0;
  for (const h of findTokens(text)) {
    if (h.start > at) out.push(text.slice(at, h.start));
    out.push(h.tok);
    at = h.end;
  }
  if (at < text.length) out.push(text.slice(at));
  return out;
}

/** Tokens found in a text node's SOURCE (``raw``), placed in its rendered
 *  ``value``. They differ when the source holds escapes or entities: a token
 *  is one only if it is spelled out in the source, exactly as the backend
 *  reads it; one the source does not spell (``{\{…}}``) stays literal. */
export function splitSourceTokens(raw: string, value: string): (string | NoteToken)[] {
  if (raw === value) return splitTokens(value);
  const out: (string | NoteToken)[] = [];
  let at = 0;
  for (const h of findTokens(raw)) {
    const i = value.indexOf(h.raw, at);
    if (i < 0) continue; // spelled differently once rendered: leave it literal
    if (i > at) out.push(value.slice(at, i));
    out.push(h.tok);
    at = i + h.raw.length;
  }
  if (at < value.length) out.push(value.slice(at));
  return out;
}

// --- remark plugin -----------------------------------------------------------
// mdast nodes are typed loosely here on purpose: the plugin touches only
// `type`, `value`, `children` and `data.hName/hProperties`.

const SKIP = new Set(["code", "inlineCode", "html", "math", "inlineMath"]);

function tokenNode(tok: NoteToken, block: boolean): any {
  const hName = tok.kind === "ref" ? "report-ref" : block ? "report-embed" : "report-embed-inline";
  return {
    type: tok.kind === "ref" ? "reportRef" : "reportEmbed",
    data: { hName, hProperties: { token: tok.key } },
    children: [],
  };
}

function sourceOf(node: any, src: string | null): string {
  const a = node?.position?.start?.offset;
  const b = node?.position?.end?.offset;
  return src != null && typeof a === "number" && typeof b === "number" ? src.slice(a, b) : node.value;
}

function transform(node: any, src: string | null): void {
  if (!node || !Array.isArray(node.children)) return;
  const next: any[] = [];
  for (const child of node.children) {
    if (SKIP.has(child.type)) {
      next.push(child);
      continue;
    }
    if (child.type === "text" && typeof child.value === "string") {
      const parts = splitSourceTokens(sourceOf(child, src), child.value);
      if (parts.length === 1 && typeof parts[0] === "string") {
        next.push(child);
        continue;
      }
      for (const p of parts) next.push(typeof p === "string" ? { type: "text", value: p } : tokenNode(p, false));
      continue;
    }
    transform(child, src);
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
  return (tree: any, file?: any) => {
    const v = file?.value;
    transform(tree, typeof v === "string" ? v : v != null ? String(v) : null);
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
