import { describe, expect, it } from "vitest";

import {
  classifyPreview,
  childPath,
  expandAncestors,
  fileExtension,
  foldPage,
  formatSize,
  markFailed,
  markLoading,
  mergeExpanded,
  nextResetPhase,
  ROOT_PATH,
  sandboxTone,
  shouldSendReset,
} from "@/lib/wstree";
import type { DirState, ResetPhase } from "@/lib/wstree";
import type {
  WorkspaceFileEntry,
  WorkspaceFilePage,
  WorkspacePreview,
} from "@/types/generated/api";

const entry = (
  name: string,
  path: string,
  kind: WorkspaceFileEntry["kind"],
  size: number | null = null,
): WorkspaceFileEntry => ({
  name,
  path,
  kind,
  size,
  mtime: "2026-12-23T00:00:00+00:00",
});

const page = (
  path: string,
  entries: WorkspaceFileEntry[],
  next_cursor: string | null = null,
): WorkspaceFilePage => ({ path, entries, next_cursor });

const preview = (
  path: string,
  kind: WorkspacePreview["kind"],
  media_type = "text/plain",
): WorkspacePreview => ({
  path,
  kind,
  media_type,
  size: 10,
  mtime: null,
  text: kind === "text" ? "body" : null,
});

describe("childPath", () => {
  it("root children have no leading ./", () => {
    expect(childPath(ROOT_PATH, "a.txt")).toBe("a.txt");
    expect(childPath("notes", "a.md")).toBe("notes/a.md");
  });
});

describe("expandAncestors", () => {
  it("always includes the root", () => {
    expect(expandAncestors(null)).toEqual([ROOT_PATH]);
    expect(expandAncestors("")).toEqual([ROOT_PATH]);
    expect(expandAncestors(ROOT_PATH)).toEqual([ROOT_PATH]);
  });
  it("a top-level file needs only the root", () => {
    expect(expandAncestors("a.txt")).toEqual([ROOT_PATH]);
  });
  it("a deep link opens every ancestor dir, root first", () => {
    expect(expandAncestors("notes/a/plan.md")).toEqual([
      ROOT_PATH,
      "notes",
      "notes/a",
    ]);
  });
});

describe("mergeExpanded", () => {
  it("link ancestors open, user toggles override in both directions", () => {
    const anc = expandAncestors("notes/a/plan.md");
    expect(mergeExpanded(anc, {})).toEqual({
      [ROOT_PATH]: true,
      notes: true,
      "notes/a": true,
    });
    // closing a link-seeded ancestor sticks until the user opens it again
    expect(mergeExpanded(anc, { notes: false }).notes).toBe(false);
    // opening a dir the link never touched
    expect(mergeExpanded(anc, { other: true }).other).toBe(true);
    // the root cannot be collapsed — its rows ARE the tree
    expect(mergeExpanded(anc, { ".": false })[ROOT_PATH]).toBe(true);
  });
});

describe("foldPage", () => {
  const base: Record<string, DirState> = {
    notes: {
      status: "ready",
      entries: [entry("x", "notes/x", "file")],
      nextCursor: "c1",
      error: null,
    },
  };
  it("replace overwrites entries and takes the new cursor", () => {
    const out = foldPage(
      base,
      "notes",
      page("notes", [entry("y", "notes/y", "file")], "c2"),
      "replace",
    );
    expect(out.notes.entries.map((e) => e.name)).toEqual(["y"]);
    expect(out.notes.nextCursor).toBe("c2");
    expect(out.notes.status).toBe("ready");
    expect(out.notes.error).toBeNull();
  });
  it("append concatenates onto the held entries", () => {
    const out = foldPage(
      base,
      "notes",
      page("notes", [entry("y", "notes/y", "file")], null),
      "append",
    );
    expect(out.notes.entries.map((e) => e.name)).toEqual(["x", "y"]);
    expect(out.notes.nextCursor).toBeNull();
  });
  it("does not mutate the previous map", () => {
    foldPage(base, "notes", page("notes", []), "replace");
    expect(base.notes.entries).toHaveLength(1);
  });
});

describe("markLoading / markFailed", () => {
  it("loading keeps prior entries visible under the spinner", () => {
    const had: Record<string, DirState> = {
      a: {
        status: "ready",
        entries: [entry("f", "a/f", "file")],
        nextCursor: null,
        error: null,
      },
    };
    const out = markLoading(had, "a");
    expect(out.a.status).toBe("loading");
    expect(out.a.entries).toHaveLength(1);
  });
  it("loading on an unseen dir starts a bare row", () => {
    const out = markLoading({}, "new");
    expect(out.new).toEqual({
      status: "loading",
      entries: [],
      nextCursor: null,
      error: null,
    });
  });
  it("failed retains entries and carries the message beside them", () => {
    const had: Record<string, DirState> = {
      a: {
        status: "ready",
        entries: [entry("f", "a/f", "file")],
        nextCursor: "n",
        error: null,
      },
    };
    const out = markFailed(had, "a", "network down");
    expect(out.a.status).toBe("failed");
    expect(out.a.error).toBe("network down");
    expect(out.a.entries).toHaveLength(1);
    expect(out.a.nextCursor).toBe("n");
  });
});

describe("fileExtension", () => {
  it("takes the final extension of the basename", () => {
    expect(fileExtension("notes/readme.MD")).toBe("md");
    expect(fileExtension("archive.tar.gz")).toBe("gz");
    expect(fileExtension("notes")).toBe("");
    // A leading dot is the whole name (a dotfile), not an extension.
    expect(fileExtension(".env")).toBe("");
  });
});

describe("classifyPreview", () => {
  it("a 413 refusal is the too-large download card", () => {
    expect(classifyPreview({ preview: null, failureStatus: 413 })).toBe(
      "too-large",
    );
  });
  it("no answer yet is none", () => {
    expect(classifyPreview({ preview: null, failureStatus: null })).toBe(
      "none",
    );
    expect(classifyPreview({ preview: null, failureStatus: 500 })).toBe("none");
  });
  it("server kinds map through", () => {
    expect(
      classifyPreview({
        preview: preview("p.png", "image"),
        failureStatus: null,
      }),
    ).toBe("image");
    expect(
      classifyPreview({
        preview: preview("p.bin", "binary"),
        failureStatus: null,
      }),
    ).toBe("download");
  });
  it("text routes to the renderer the extension earns", () => {
    expect(
      classifyPreview({
        preview: preview("a.md", "text"),
        failureStatus: null,
      }),
    ).toBe("markdown");
    expect(
      classifyPreview({
        preview: preview("a.py", "text"),
        failureStatus: null,
      }),
    ).toBe("code");
    expect(
      classifyPreview({ preview: preview("a", "text"), failureStatus: null }),
    ).toBe("text");
  });
  it("web assets never render, even as source — download card", () => {
    expect(
      classifyPreview({
        preview: preview("page.html", "text"),
        failureStatus: null,
      }),
    ).toBe("download");
    expect(
      classifyPreview({
        preview: preview("logo.svg", "text"),
        failureStatus: null,
      }),
    ).toBe("download");
  });
});

describe("formatSize", () => {
  it("null is an em dash, not a fake zero", () => {
    expect(formatSize(null)).toBe("—");
  });
  it("bytes below 1K are literal", () => {
    expect(formatSize(0)).toBe("0 B");
    expect(formatSize(1023)).toBe("1023 B");
  });
  it("scales with one decimal under 10 units", () => {
    expect(formatSize(1024)).toBe("1.0 KB");
    expect(formatSize(1536)).toBe("1.5 KB");
    expect(formatSize(10 * 1024)).toBe("10 KB");
    expect(formatSize(5 * 1024 * 1024)).toBe("5.0 MB");
  });
});

describe("sandboxTone", () => {
  it("running is healthy sky, absent/stopped neutral stone", () => {
    expect(sandboxTone("running")).toBe("sky");
    expect(sandboxTone("absent")).toBe("stone");
    expect(sandboxTone("stopped")).toBe("stone");
  });
  it("disabled/unknown are the amber notice", () => {
    expect(sandboxTone("disabled")).toBe("amber");
    expect(sandboxTone("unknown")).toBe("amber");
  });
});

describe("reset state machine", () => {
  it("confirm sends exactly once, and only from confirming", () => {
    let p: ResetPhase = "idle";
    p = nextResetPhase(p, "ask");
    expect(p).toBe("confirming");
    expect(shouldSendReset("confirm")).toBe(true);
    p = nextResetPhase(p, "confirm");
    expect(p).toBe("sending");
    // a second confirm does nothing (no double POST)
    expect(nextResetPhase(p, "confirm")).toBe("sending");
  });
  it("sending cannot be cancelled mid-flight", () => {
    expect(nextResetPhase("sending", "cancel")).toBe("sending");
    expect(nextResetPhase("sending", "close")).toBe("sending");
  });
  it("ok/fail resolve sending; close returns to idle", () => {
    expect(nextResetPhase("sending", "ok")).toBe("done");
    expect(nextResetPhase("sending", "fail")).toBe("failed");
    expect(nextResetPhase("done", "close")).toBe("idle");
    expect(nextResetPhase("failed", "close")).toBe("idle");
  });
  it("failed can re-arm directly (the confirmation was already given)", () => {
    expect(nextResetPhase("failed", "ask")).toBe("confirming");
    // done does NOT re-arm: a completed reset needs a fresh dialog session
    expect(nextResetPhase("done", "ask")).toBe("done");
  });
  it("ask is ignored once the flow has started", () => {
    expect(nextResetPhase("confirming", "ask")).toBe("confirming");
    expect(nextResetPhase("sending", "ask")).toBe("sending");
  });
});
