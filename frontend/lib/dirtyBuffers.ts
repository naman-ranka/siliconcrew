// Unsaved editor buffers, by session + path. Lint, Simulate and Synthesize
// read files from disk, so a run started while the editor shows an unsaved
// fix would check the OLD file and report it as the result (persona round 2:
// "Lint passed" next to a dirty buffer of garbage; a sim FAIL with the fix on
// screen). runCommand saves these first, the way an IDE saves before a build.
// Each open editor tab registers a saver while it is dirty and removes it
// when clean or unmounted; nothing here holds file content.

type Saver = () => Promise<void>;

const savers = new Map<string, Saver>();
const key = (sessionId: string, path: string) => `${sessionId}\u0000${path}`;

export function registerDirtyBuffer(sessionId: string, path: string, save: Saver): () => void {
  const k = key(sessionId, path);
  savers.set(k, save);
  return () => {
    if (savers.get(k) === save) savers.delete(k);
  };
}

/** Paths with unsaved edits in this session. */
export function dirtyPaths(sessionId: string): string[] {
  const prefix = `${sessionId}\u0000`;
  return Array.from(savers.keys())
    .filter((k) => k.startsWith(prefix))
    .map((k) => k.slice(prefix.length));
}

/**
 * Save every unsaved buffer of this session. Returns the saved paths. Throws
 * on the first failed save (with the path in the message) so the caller runs
 * nothing rather than running against a file the user did not mean.
 */
export async function saveDirtyBuffers(sessionId: string): Promise<string[]> {
  const saved: string[] = [];
  for (const path of dirtyPaths(sessionId)) {
    const save = savers.get(key(sessionId, path));
    if (!save) continue;
    try {
      await save();
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      throw new Error(`Couldn't save ${path} before running: ${msg}`);
    }
    saved.push(path);
  }
  return saved;
}
