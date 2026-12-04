import fs from "node:fs";
import path from "node:path";

/**
 * The REAL tool registry, read from the backend source the frontend talks to.
 *
 * `src/api/tool_catalog.py`'s `build_catalog()` introspects the `@tool`
 * wrappers in `src/tools/wrappers.py` and serves each tool's name, category and
 * policy flags to the UI. A vitest run has no Python, so this reads the same
 * declarations straight out of that file — no checked-in snapshot to go stale,
 * which is the whole point: the coverage test must fail when a tool is renamed,
 * merged or deleted, not when someone forgets to regenerate a fixture.
 *
 * The parse is deliberately strict. If wrappers.py changes shape, this throws
 * loudly rather than reporting an empty registry that would make every
 * completeness assertion vacuously pass.
 */

export interface BackendTool {
  name: string;
  category: string;
  protected: boolean;
  mutates: boolean;
  asyncJob: boolean;
  surfaces: string[];
}

const WRAPPERS = path.resolve(__dirname, "../../../src/tools/wrappers.py");

/** The named surface sets the registry declares (`ALL_SURFACES = ("agent", ...)`),
 *  read from the same file rather than copied — a set whose membership changed
 *  would otherwise silently change what this parse believes. */
function namedSurfaceSets(src: string): Record<string, string[]> {
  const sets: Record<string, string[]> = {};
  for (const m of Array.from(src.matchAll(/^([A-Z][A-Z_]*)\s*=\s*\(([^)]*)\)/gm))) {
    const values = Array.from(m[2].matchAll(/"(\w+)"/g)).map((v) => v[1]);
    if (values.length) sets[m[1]] = values;
  }
  return sets;
}

/** `@policy(...)` argument text → the fields we care about. */
function parsePolicyArgs(argText: string, surfaceSets: Record<string, string[]>): Omit<BackendTool, "name"> {
  const str = (key: string): string | null =>
    new RegExp(`${key}\\s*=\\s*"([^"]*)"`).exec(argText)?.[1] ?? null;
  const bool = (key: string): boolean | null => {
    const m = new RegExp(`${key}\\s*=\\s*(True|False)`).exec(argText);
    return m ? m[1] === "True" : null;
  };

  const category = str("category");
  const isProtected = bool("protected");
  const mutates = bool("mutates");
  const asyncJob = bool("async_job");
  if (category === null || isProtected === null || mutates === null || asyncJob === null) {
    throw new Error(`unparseable @policy(...): ${argText}`);
  }

  // surfaces=<a named set> | ("agent", "mcp") | ("agent",) | frozenset({...})
  const rawSurfaces =
    /surfaces\s*=\s*(frozenset\([^)]*\)|\([^)]*\)|\w+)/.exec(argText)?.[1]?.trim() ?? "";
  const surfaces =
    surfaceSets[rawSurfaces] ?? Array.from(rawSurfaces.matchAll(/"(\w+)"/g)).map((m) => m[1]);
  if (surfaces.length === 0) {
    throw new Error(`unparseable surfaces=: ${argText}`);
  }

  return { category, protected: isProtected, mutates, asyncJob, surfaces };
}

let cached: BackendTool[] | null = null;

const POLICY_PY = path.resolve(__dirname, "../../../src/tools/policy.py");
const PLUGINS_DIR = path.resolve(__dirname, "../../../plugins");

/** Every `@policy(...)`-decorated def in one Python source. */
function parseTools(src: string, surfaceSets: Record<string, string[]>): BackendTool[] {
  // @policy( ... ) immediately above (or a comment away from) `def <name>(`.
  const blocks = Array.from(
    src.matchAll(/@policy\(([\s\S]*?)\)\n(?:#[^\n]*\n)*def\s+(\w+)\s*\(/g)
  );
  return blocks.map(([, argText, name]) => ({ name, ...parsePolicyArgs(argText, surfaceSets) }));
}

/**
 * Tools contributed by bundled plugins that are on by default
 * (`plugins/<name>/siliconcrew-plugin.yaml`, `enabled_by_default: true`).
 * Only Python-entry tools (`- module:attr`) are read: they declare `@policy`
 * exactly like core tools. Read from the manifests rather than listed here, so
 * a plugin that is added, removed or switched off changes this set with it.
 */
function bundledPluginTools(surfaceSets: Record<string, string[]>): BackendTool[] {
  if (!fs.existsSync(PLUGINS_DIR)) return [];
  const out: BackendTool[] = [];
  for (const dir of fs.readdirSync(PLUGINS_DIR).sort()) {
    const manifest = path.join(PLUGINS_DIR, dir, "siliconcrew-plugin.yaml");
    if (dir.startsWith(".") || dir.startsWith("_") || !fs.existsSync(manifest)) continue;
    const yaml = fs.readFileSync(manifest, "utf8");
    if (!/^enabled_by_default:\s*true\s*$/m.test(yaml)) continue;
    const entries = Array.from(yaml.matchAll(/^\s*-\s*([A-Za-z_][\w.]*):(\w+)\s*$/gm));
    for (const [, mod, attr] of entries) {
      const file = path.join(PLUGINS_DIR, dir, `${mod.replace(/\./g, "/")}.py`);
      const tools = parseTools(fs.readFileSync(file, "utf8"), surfaceSets);
      const tool = tools.find((t) => t.name === attr);
      if (!tool) {
        throw new Error(`plugin ${dir}: entry ${mod}:${attr} has no @policy def in ${file}`);
      }
      out.push(tool);
    }
  }
  return out;
}

/** Every registered tool, exactly as the backend declares it. */
export function backendTools(): BackendTool[] {
  if (cached) return cached;
  if (!fs.existsSync(WRAPPERS)) {
    throw new Error(
      `backend tool registry not found at ${WRAPPERS} — the frontend's tool ` +
        `coverage test must run from a full repo checkout`
    );
  }
  const src = fs.readFileSync(WRAPPERS, "utf8");
  // Named surface sets live in src/tools/policy.py (re-exported by wrappers).
  const surfaceSets = {
    ...namedSurfaceSets(fs.existsSync(POLICY_PY) ? fs.readFileSync(POLICY_PY, "utf8") : ""),
    ...namedSurfaceSets(src),
  };
  const core = parseTools(src, surfaceSets);

  // Cross-check against the core registry list itself, so a tool the regex
  // missed (or a tool defined but never registered) is a loud failure, not a
  // silent hole in every completeness assertion below.
  const listed = Array.from(
    /CORE_TOOLS\s*=\s*\[([\s\S]*?)\n\]/.exec(src)?.[1].matchAll(/^\s{4}(\w+),/gm) ?? []
  ).map((m) => m[1]);
  const parsed = new Set(core.map((t) => t.name));
  const missing = listed.filter((n) => !parsed.has(n));
  const extra = core.map((t) => t.name).filter((n) => !listed.includes(n));
  if (listed.length === 0 || missing.length > 0 || extra.length > 0) {
    throw new Error(
      `wrappers.py parse disagrees with CORE_TOOLS — missing [${missing}], extra [${extra}]`
    );
  }

  const tools = [...core, ...bundledPluginTools(surfaceSets)];
  cached = tools;
  return tools;
}

/** The tools the Command Surface / REST /invoke get (catalog membership). */
export function uiCatalogTools(): BackendTool[] {
  return backendTools().filter((t) => t.surfaces.includes("ui"));
}

export function backendToolNames(): Set<string> {
  return new Set(backendTools().map((t) => t.name));
}
