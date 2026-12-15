/**
 * The staged-attachment tray (T14.8 follow-up): the bug this module's shape
 * exists for is that staging on bare `/chat` births the thread mid-upload,
 * and the active-id/route flip remounts the composer — component state died,
 * so the chips vanished while the backend dutifully kept the bytes. The tray
 * therefore lives outside React, scoped by owner, and these tests pin the
 * ownership semantics the composer and `useChat.upload` rely on:
 *
 * - chips staged while bare are invisible to any real thread until *adopted*;
 * - adoption is once-only and belongs to the birth, not to any later caller;
 * - staging under a different owner replaces the tray (one conversation's
 *   draft at a time);
 * - mutations notify subscribers and never mutate the previous snapshot
 *   (`useSyncExternalStore` requires both).
 */

import { beforeEach, describe, expect, it, vi } from "vitest";

import type { DraftChip } from "@/lib/attachDraft";

type AttachDraft = typeof import("@/lib/attachDraft");

let mod: AttachDraft;

function chip(key: string, over: Partial<DraftChip> = {}) {
  return {
    key,
    name: `${key}.png`,
    size: 10,
    status: "uploading" as const,
    progress: 0,
    attachmentId: null,
    error: null,
    ...over,
  };
}

beforeEach(async () => {
  vi.resetModules();
  mod = await import("@/lib/attachDraft");
});

describe("attachDraft ownership", () => {
  it("bare chips are invisible to a real thread until adopted", () => {
    mod.addChip(null, chip("a"));
    expect(mod.chipsFor(mod.getAttachDraft(), null)).toHaveLength(1);
    expect(mod.chipsFor(mod.getAttachDraft(), "t-1")).toHaveLength(0);

    mod.adoptAttachDraft("t-1");
    const draft = mod.getAttachDraft();
    expect(draft.owner).toBe("t-1");
    expect(mod.chipsFor(draft, "t-1")).toHaveLength(1);
    expect(mod.chipsFor(draft, null)).toHaveLength(0);
  });

  it("adoption is once-only: a stray later call cannot steal the tray", () => {
    mod.addChip("t-1", chip("a"));
    mod.adoptAttachDraft("t-2"); // owner is already t-1 — no-op
    expect(mod.getAttachDraft().owner).toBe("t-1");
    expect(mod.chipsFor(mod.getAttachDraft(), "t-2")).toHaveLength(0);
  });

  it("adoption with an empty tray does not claim ownership", () => {
    mod.adoptAttachDraft("t-9");
    expect(mod.getAttachDraft().owner).toBeNull();
  });

  it("staging under a different owner replaces the tray", () => {
    mod.addChip(null, chip("a"));
    mod.addChip("t-1", chip("b"));
    const draft = mod.getAttachDraft();
    expect(draft.owner).toBe("t-1");
    expect(mod.chipsFor(draft, "t-1").map((c) => c.key)).toEqual(["b"]);
    expect(mod.chipsFor(draft, null)).toHaveLength(0);
  });

  it("clear only empties the tray it is addressed to", () => {
    mod.addChip("t-1", chip("a"));
    mod.clearAttachDraft("t-2");
    expect(mod.chipsFor(mod.getAttachDraft(), "t-1")).toHaveLength(1);
    mod.clearAttachDraft("t-1");
    expect(mod.chipsFor(mod.getAttachDraft(), "t-1")).toHaveLength(0);
  });
});

describe("attachDraft lifecycle", () => {
  it("patch walks uploading → ready and carries the id", () => {
    mod.addChip(null, chip("a"));
    mod.patchChip("a", { progress: 0.5 });
    expect(mod.chipsFor(mod.getAttachDraft(), null)[0].progress).toBe(0.5);
    mod.patchChip("a", {
      status: "ready",
      progress: 1,
      attachmentId: "att-1",
    });
    const ready = mod.chipsFor(mod.getAttachDraft(), null)[0];
    expect(ready.status).toBe("ready");
    expect(ready.attachmentId).toBe("att-1");
    // an unknown key is a no-op, not a crash (a late callback from a chip the
    // user already removed must be inert)
    mod.patchChip("ghost", { status: "error" });
    expect(mod.chipsFor(mod.getAttachDraft(), null)).toHaveLength(1);
  });

  it("remove drops one chip and keeps the rest", () => {
    mod.addChip(null, chip("a"));
    mod.addChip(null, chip("b"));
    mod.removeChip("a");
    expect(mod.chipsFor(mod.getAttachDraft(), null).map((c) => c.key)).toEqual([
      "b",
    ]);
  });

  it("mutations notify subscribers and never mutate the old snapshot", () => {
    const listener = vi.fn();
    const unsubscribe = mod.subscribeAttachDraft(listener);
    const before = mod.getAttachDraft();
    mod.addChip(null, chip("a"));
    const after = mod.getAttachDraft();
    expect(listener).toHaveBeenCalledTimes(1);
    expect(after).not.toBe(before); // new object identity (useSyncExternalStore)
    expect(before.chips).toHaveLength(0); // the old snapshot is untouched
    unsubscribe();
    mod.addChip(null, chip("b"));
    expect(listener).toHaveBeenCalledTimes(1); // unsubscribed: silent
  });
});
