// Tiny shared helpers for the launcher surfaces.

export const plural = (n: number, w: string): string => `${n} ${w}${n === 1 ? "" : "s"}`;

// Stable group swatch — indexed by the group's position in the projects list,
// so a group keeps its color across views without persisting anything.
export const GROUP_SWATCH = [
  "hsl(14 63% 60%)",
  "hsl(210 47% 61%)",
  "hsl(136 49% 49%)",
  "hsl(43 73% 49%)",
  "hsl(280 42% 63%)",
];

export const groupSwatch = (index: number): string =>
  GROUP_SWATCH[(index < 0 ? 0 : index) % GROUP_SWATCH.length];

/** Workspace-dir slug for a session name (mirrors the prototype). */
export const slugify = (x: string): string =>
  x
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_|_$/g, "");

// Leading words that say "please make me" rather than what the block IS, and
// trailing connectives a word cap can leave dangling ("fifo_with").
const LEAD_FILLER = new Set([
  "a", "an", "the", "please", "i", "we", "want", "need", "would", "like", "to",
  "can", "could", "you", "me", "us", "let", "lets", "s", "d", "m", "ll", "ve",
  "re", "am", "building", "designing", "making", "design", "build",
  "create", "make", "write", "implement", "generate",
]);
const TAIL_FILLER = new Set([
  "a", "an", "the", "with", "and", "or", "of", "on", "for", "in", "to", "that",
  "which", "at", "using", "from", "by",
]);
const NAME_MAX_WORDS = 5;
const NAME_MAX_CHARS = 40;

/**
 * Workspace name for a prompt-first start: the first few words that describe
 * the block ("An 8-deep synchronous FIFO with flags…" → "8_deep_synchronous_fifo"),
 * slug-safe so it is also the workspace dir. Deliberately dumb and local — no
 * model call to name a folder; the user can rename it from the launcher.
 */
export function workspaceNameFromPrompt(prompt: string): string {
  const words = prompt.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);
  let i = 0;
  while (i < words.length && LEAD_FILLER.has(words[i])) i++;
  const picked: string[] = [];
  let len = 0;
  for (const w of words.slice(i)) {
    if (picked.length >= NAME_MAX_WORDS) break;
    if (picked.length > 0 && len + 1 + w.length > NAME_MAX_CHARS) break;
    picked.push(w.slice(0, NAME_MAX_CHARS));
    len += (picked.length > 1 ? 1 : 0) + Math.min(w.length, NAME_MAX_CHARS);
  }
  while (picked.length > 1 && TAIL_FILLER.has(picked[picked.length - 1])) picked.pop();
  return picked.join("_") || "untitled";
}

/** First name in `base`, `base_2`, `base_3`… not already taken. */
export function uniqueName(base: string, taken: ReadonlySet<string>): string {
  if (!taken.has(base)) return base;
  for (let n = 2; ; n++) {
    const candidate = `${base}_${n}`;
    if (!taken.has(candidate)) return candidate;
  }
}
