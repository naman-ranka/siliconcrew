// The exact call, as a designer reads it: `run_simulation(sim_top="uart_tb")`,
// not a JSON blob. Used by ToolCallLine's expanded "Call" section.
//
// Honesty: the activity log COMPACTS what it records (attempt_logger.py
// `_compact_value`): long strings become {preview, length}, long lists become
// {type: "list", length, head}, deep values become "<truncated-depth>". Those
// shapes are rendered as what they are ("…(truncated in log, 4,812 chars)"),
// never as if they were the real argument. Values this view shortens itself
// (a full file body streamed into the chat) say so differently ("shortened
// here"), so the two can't be confused.

const DISPLAY_MAX = 160;
const LOG_TRUNC_SUFFIX = "...(truncated)";

function isCompactedString(v: unknown): v is { preview: string; length: number } {
  if (!v || typeof v !== "object" || Array.isArray(v)) return false;
  const o = v as Record<string, unknown>;
  const keys = Object.keys(o);
  return keys.length === 2 && typeof o.preview === "string" && typeof o.length === "number";
}

function isCompactedList(v: unknown): v is { type: "list"; length: number; head: unknown[] } {
  if (!v || typeof v !== "object" || Array.isArray(v)) return false;
  const o = v as Record<string, unknown>;
  return o.type === "list" && typeof o.length === "number" && Array.isArray(o.head);
}

const n = (x: number) => x.toLocaleString("en-US");

function shortString(s: string): string {
  if (s.length <= DISPLAY_MAX) return JSON.stringify(s);
  return `${JSON.stringify(s.slice(0, DISPLAY_MAX))}…(${n(s.length)} chars, shortened here)`;
}

/** One argument value as text. */
export function formatArgValue(v: unknown): string {
  if (v === "<truncated-depth>") return "…(truncated in log)";
  if (isCompactedString(v)) {
    const cut = v.preview.endsWith(LOG_TRUNC_SUFFIX) || v.preview.length < v.length;
    const preview = v.preview.endsWith(LOG_TRUNC_SUFFIX)
      ? v.preview.slice(0, -LOG_TRUNC_SUFFIX.length)
      : v.preview;
    if (!cut) return shortString(preview);
    const shown = preview.length > DISPLAY_MAX ? preview.slice(0, DISPLAY_MAX) : preview;
    return `${JSON.stringify(shown)}…(truncated in log, ${n(v.length)} chars)`;
  }
  if (isCompactedList(v)) {
    const head = v.head.map(formatArgValue).join(", ");
    return `[${head}, …](truncated in log, ${v.head.length} of ${n(v.length)} shown)`;
  }
  if (typeof v === "string") return shortString(v);
  if (Array.isArray(v)) return `[${v.map(formatArgValue).join(", ")}]`;
  if (v && typeof v === "object") {
    const parts = Object.entries(v as Record<string, unknown>).map(
      ([k, val]) => `${k}: ${formatArgValue(val)}`
    );
    return `{${parts.join(", ")}}`;
  }
  return JSON.stringify(v) ?? String(v);
}

/** Does any argument carry the log's compaction marks? */
export function argsTruncatedInLog(args: Record<string, unknown> | null | undefined): boolean {
  const walk = (v: unknown): boolean => {
    if (v === "<truncated-depth>") return true;
    if (isCompactedString(v)) return v.preview.endsWith(LOG_TRUNC_SUFFIX) || v.preview.length < v.length;
    if (isCompactedList(v)) return true;
    if (Array.isArray(v)) return v.some(walk);
    if (v && typeof v === "object") return Object.values(v).some(walk);
    return false;
  };
  return Object.values(args ?? {}).some(walk);
}

/** `tool(a=1, b="x")` on one line when it fits, else one argument per line. */
export function formatToolCall(tool: string, args: Record<string, unknown> | null | undefined): string {
  const parts = Object.entries(args ?? {}).map(([k, v]) => `${k}=${formatArgValue(v)}`);
  const oneLine = `${tool}(${parts.join(", ")})`;
  if (parts.length <= 1 && oneLine.length <= 100) return oneLine;
  if (oneLine.length <= 80) return oneLine;
  return `${tool}(\n${parts.map((p) => `  ${p}`).join(",\n")}\n)`;
}
