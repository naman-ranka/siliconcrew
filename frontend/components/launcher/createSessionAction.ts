// The create-workspace action, extracted from CreateSessionModal's submit so
// the post-sign-in intent replay (E2) re-runs EXACTLY the same logic —
// including group resolution and its 409 re-match — instead of duplicating
// it. Pure module (no hooks): reads store state via getState, so both the
// modal and the Launcher's replay effect can call it.

import { useStore } from "@/lib/store";
import { useWorkbenchUiStore } from "@/lib/workbenchUiStore";
import type { ViewMode } from "@/lib/nav";
import { setPendingFirstPrompt } from "@/lib/firstPrompt";
import { slugify, uniqueName, workspaceNameFromPrompt } from "./util";

export interface CreateSessionInput {
  /** Raw user-typed name (slugified here, same as the modal preview). */
  name: string;
  posture: ViewMode;
  /** Raw group name; empty string = no group. */
  group: string;
}

/**
 * Resolve the group (existing by display name OR immutable slug-id; create on
 * the fly; on a 409 reload-and-re-match), create the session on the catalog
 * default model, and persist the chosen shell. Throws on failure — callers
 * own the error surface. Returns the new session id for navigation.
 */
export async function performCreate({ name, posture, group }: CreateSessionInput): Promise<string> {
  const slug = slugify(name) || "untitled";
  const { createSession, createProject } = useStore.getState();

  let projectId: string | null = null;
  const groupName = group.trim();
  if (groupName) {
    const wanted = groupName.toLowerCase();
    const wantedSlug = slugify(groupName).toLowerCase();
    const match = (list: { id: string; name: string }[]) =>
      list.find(
        (p) => p.name.toLowerCase() === wanted || p.id.toLowerCase() === wantedSlug
      );
    const existing = match(useStore.getState().projects);
    if (existing) {
      projectId = existing.id;
    } else {
      try {
        projectId = (await createProject(groupName)).id;
      } catch (err) {
        // Created elsewhere / stale list: reload and re-match instead of
        // failing the whole session creation.
        if ((err as { status?: number }).status === 409) {
          await useStore.getState().loadProjects();
          const found = match(useStore.getState().projects);
          if (!found) throw err;
          projectId = found.id;
        } else {
          throw err;
        }
      }
    }
  }

  // Model: the real catalog default (loaded by the modal / launcher);
  // sessionsApi falls back to its own default when the registry hasn't landed.
  const { defaultModel, models } = useStore.getState();
  const model = defaultModel ?? models[0]?.id ?? "gemini-3.1-flash-lite";
  const session = await createSession(slug, model, projectId);
  useWorkbenchUiStore.getState().setShell(session.id, posture);
  return session.id;
}

const randomSuffix = () => Math.random().toString(36).slice(2, 6);

// A name collision (409) on a prompt-derived name retries with the next
// suffix — the local list can be stale (another tab, another device).
const PROMPT_NAME_ATTEMPTS = 5;

/**
 * Prompt-first start (launcher composer): create a workspace named from the
 * prompt on the default model, open it in the Agent view, and park the prompt
 * so the workbench sends it as the first message once loaded (lib/firstPrompt).
 * Shared by the composer and its post-sign-in replay. Throws on failure.
 */
export async function performPromptStart(prompt: string): Promise<string> {
  const text = prompt.trim();
  if (!text) throw new Error("Describe what you want to build.");
  // The model is the catalog default — make sure the registry has landed so
  // performCreate never falls back to its hard-coded literal.
  const state = useStore.getState();
  if (!state.defaultModel && typeof state.loadModels === "function") await state.loadModels();

  const base = workspaceNameFromPrompt(text);
  const taken = new Set<string>();
  for (const s of useStore.getState().sessions) {
    taken.add(s.id);
    if (s.name) taken.add(slugify(s.name));
  }
  for (let attempt = 0; ; attempt++) {
    // Workspace ids can be global (hosted: unique across all users), so the
    // local list cannot see every clash. After two, stop counting and add a
    // short random suffix.
    const name = attempt < 2 ? uniqueName(base, taken) : `${base}_${randomSuffix()}`;
    try {
      const sessionId = await performCreate({ name, posture: "agent", group: "" });
      setPendingFirstPrompt(sessionId, text);
      return sessionId;
    } catch (err) {
      if ((err as { status?: number }).status !== 409 || attempt + 1 >= PROMPT_NAME_ATTEMPTS) throw err;
      taken.add(name);
    }
  }
}
