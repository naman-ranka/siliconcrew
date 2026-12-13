import { afterEach, describe, it, expect, vi } from "vitest";
import { openSession, replaceThreadUrl, sessionUrl } from "@/lib/nav";

// S1 URL contract: /w/{sessionId}?chat={threadId} (one layout — no `?view=`), with each
// path segment encoded individually so project-scoped ids (containing `/`)
// keep their segment structure.
describe("sessionUrl", () => {
  it("builds the plain session URL", () => {
    expect(sessionUrl("demo")).toBe("/w/demo");
  });

  it("preserves `/` structure in project-scoped ids, encoding each segment", () => {
    expect(sessionUrl("proj a/blk#1")).toBe("/w/proj%20a/blk%231");
  });

  it("appends the chat query param when given", () => {
    expect(sessionUrl("demo", { chat: "t2" })).toBe("/w/demo?chat=t2");
  });

  it("omits empty/null opts entirely", () => {
    expect(sessionUrl("demo", { chat: null })).toBe("/w/demo");
  });
});

describe("openSession", () => {
  it("pushes the built URL onto the router", () => {
    const pushed: string[] = [];
    openSession({ push: (href) => void pushed.push(href) }, "demo", { chat: "t1" });
    expect(pushed).toEqual(["/w/demo?chat=t1"]);
  });
});

describe("replaceThreadUrl", () => {
  afterEach(() => {
    window.history.replaceState(null, "", "/");
  });

  it("never carries the legacy ?view= param (one layout)", () => {
    window.history.replaceState(null, "", "/w/demo?view=agent&chat=t1");
    const replace = vi.fn();
    replaceThreadUrl({ replace }, "demo", "t2");
    expect(replace).toHaveBeenCalledWith("/w/demo?chat=t2", { scroll: false });
  });
});
