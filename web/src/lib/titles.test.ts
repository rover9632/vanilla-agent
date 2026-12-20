import { afterEach, describe, expect, it } from "vitest";

import type {
  MessagePage,
  MessageView,
  ThreadView,
} from "@/types/generated/api";
import {
  deriveTitle,
  fillDerivedTitles,
  firstUserText,
  peekDerivedTitle,
  resetTitleCache,
  seedDerivedTitle,
  threadLabel,
  UNTITLED_LABEL,
} from "@/lib/titles";

function makeMessage(
  role: MessageView["role"],
  text: string,
  seq: number,
): MessageView {
  return {
    id: `msg-${seq}`,
    seq,
    role,
    run_id: null,
    client_msg_id: null,
    created_at: "2026-01-01T00:00:00+00:00",
    parts: [{ type: "text", payload: { text }, artifact_id: null }],
  };
}

function makeThread(id: string, title: string | null): ThreadView {
  return {
    id,
    title,
    model: "gpt-x",
    permission_mode: "default",
    temperature: null,
    status: "open",
    created_at: "2026-01-01T00:00:00+00:00",
    updated_at: "2026-01-02T00:00:00+00:00",
    last_run_id: null,
  };
}

function page(messages: MessageView[]): MessagePage {
  return { messages, next_after_seq: null };
}

afterEach(() => resetTitleCache());

describe("deriveTitle", () => {
  it("collapses whitespace and keeps short text whole", () => {
    expect(deriveTitle("  fix\nthe  parser\tbug  ")).toBe("fix the parser bug");
  });

  it("strips markdown punctuation from the label", () => {
    expect(deriveTitle("# **Bold** title with `code`")).toBe(
      "Bold title with code",
    );
  });

  it("truncates at a word boundary past the budget", () => {
    // "hello " is 6 chars, so the 80-char cut lands *inside* a word — the exact
    // expectation below is what kills a "just slice it" mutant (the previous fixture
    // happened to cut between words and survived one).
    const title = deriveTitle("hello ".repeat(20) + "tail");
    expect(title).toBe(`${"hello ".repeat(13).trimEnd()}…`);
  });

  it("truncates mid-token when there is no late space to use", () => {
    const title = deriveTitle("a".repeat(200));
    expect(title).toBe(`${"a".repeat(80)}…`);
  });

  it("derives to nothing for punctuation-only text", () => {
    expect(deriveTitle("###")).toBe("");
    expect(deriveTitle("   ")).toBe("");
  });
});

describe("firstUserText", () => {
  it("skips non-user roles and joins split text parts", () => {
    const messages = [
      makeMessage("assistant", "hi there", 1),
      makeMessage("user", "first half ", 2),
    ];
    messages[1].parts.push({
      type: "text",
      payload: { text: "second half" },
      artifact_id: null,
    });
    expect(firstUserText(messages)).toBe("first half second half");
  });

  it("ignores user messages whose parts carry no text", () => {
    const empty: MessageView = {
      ...makeMessage("user", "", 1),
      parts: [{ type: "thinking", payload: {}, artifact_id: null }],
    };
    const messages = [empty, makeMessage("user", "real question", 2)];
    expect(firstUserText(messages)).toBe("real question");
  });

  it("drops the wall-clock line a stored user row ends with", () => {
    // The service appends `[Current time: …]` to every user row; a title is the
    // user's sentence, so a short first message must not become
    // "hi [Current time: …]" in the sidebar.
    const messages = [
      makeMessage(
        "user",
        "hi\n[Current time: 2026-12-20 14:32 (UTC+08:00) Sunday]",
        1,
      ),
    ];
    expect(firstUserText(messages)).toBe("hi");
  });

  it("returns null with no usable user text", () => {
    expect(firstUserText([])).toBeNull();
    expect(firstUserText([makeMessage("assistant", "only me", 1)])).toBeNull();
  });
});

describe("cache + threadLabel", () => {
  it("prefers the server title over any derived one", () => {
    seedDerivedTitle("t1", "derived");
    expect(threadLabel("t1", "stored")).toBe("stored");
    expect(threadLabel("t1", "   ")).toBe("derived");
  });

  it("falls back to the untitled label", () => {
    expect(threadLabel("unknown", null)).toBe(UNTITLED_LABEL);
  });

  it("does not cache empty derivations", () => {
    seedDerivedTitle("t2", "###");
    expect(peekDerivedTitle("t2")).toBeNull();
  });
});

describe("fillDerivedTitles", () => {
  it("fills only unnamed, uncached threads", async () => {
    const asked: string[] = [];
    const fetchPage = async (id: string): Promise<MessagePage> => {
      asked.push(id);
      return page([makeMessage("user", `question from ${id}`, 1)]);
    };
    const threads = [
      makeThread("named", "has a title"),
      makeThread("plain", null),
    ];
    seedDerivedTitle("cached", "already known");
    threads.push(makeThread("cached", null));

    const seeded = await fillDerivedTitles(threads, { fetchPage });
    expect(seeded).toBe(1);
    expect(asked).toEqual(["plain"]);
    expect(threadLabel("plain", null)).toBe("question from plain");
    expect(threadLabel("cached", null)).toBe("already known");
  });

  it("swallows per-thread failures into the fallback label", async () => {
    const fetchPage = async (id: string): Promise<MessagePage> => {
      if (id === "broken") throw new Error("boom");
      return page([makeMessage("user", "fine", 1)]);
    };
    const threads = [makeThread("broken", null), makeThread("ok", null)];
    const seeded = await fillDerivedTitles(threads, { fetchPage });
    expect(seeded).toBe(1); // the failure seeded nothing, the other did
    expect(threadLabel("broken", null)).toBe(UNTITLED_LABEL);
    expect(threadLabel("ok", null)).toBe("fine");
  });

  it("stops on abort and does not seed stale results", async () => {
    const controller = new AbortController();
    const fetchPage = async (): Promise<MessagePage> => {
      controller.abort();
      return page([makeMessage("user", "late", 1)]);
    };
    const seeded = await fillDerivedTitles([makeThread("t", null)], {
      fetchPage,
      signal: controller.signal,
    });
    expect(seeded).toBe(0);
    expect(peekDerivedTitle("t")).toBeNull();
  });

  it("skips a thread another fill is already fetching", async () => {
    // Two refreshes landing close together (event-driven + mount) must not double-read
    // the same thread's first page: the inflight set is what makes fill idempotent.
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    let asked = 0;
    const fetchPage = async (): Promise<MessagePage> => {
      asked += 1;
      await gate;
      return page([makeMessage("user", "single flight", 1)]);
    };
    const threads = [makeThread("t1", null)];
    const first = fillDerivedTitles(threads, { fetchPage });
    const second = fillDerivedTitles(threads, { fetchPage });
    release();
    const [a, b] = await Promise.all([first, second]);
    expect(asked).toBe(1);
    expect(a + b).toBe(1);
  });

  it("bounded concurrency: a slow server still fills everything", async () => {
    let active = 0;
    let peaked = 0;
    const fetchPage = async (id: string): Promise<MessagePage> => {
      active += 1;
      peaked = Math.max(peaked, active);
      await new Promise((resolve) => setTimeout(resolve, 5));
      active -= 1;
      return page([makeMessage("user", `q ${id}`, 1)]);
    };
    const threads = Array.from({ length: 7 }, (_, i) =>
      makeThread(`t${i}`, null),
    );
    const seeded = await fillDerivedTitles(threads, {
      fetchPage,
      concurrency: 3,
    });
    expect(seeded).toBe(7);
    expect(peaked).toBeLessThanOrEqual(3);
  });
});
