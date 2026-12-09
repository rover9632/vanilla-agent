import { describe, expect, it } from "vitest";

import { emptyChat, reduceAll, runs } from "@/lib/reduce";
import { buildTranscript } from "@/lib/transcript";
import type { TranscriptItem, TurnItem } from "@/lib/transcript";
import {
  makeBubbleUi,
  makeEvent,
  makeMessage,
  makePart,
  makeRunUi,
  makeTextMessage,
  makeToolCallUi,
} from "@/lib/testing";
import type { MessageView } from "@/types/generated/api";

/**
 * The card rules (`lib/transcript.ts`'s three), asserted on the data rather than on markup:
 * a tool call and its answer are one card, a run is one card, and a user row ends a card.
 *
 * These are the rules the flat row list got wrong, and the reason they live in a pure module
 * is that the interesting cases are *sequences* of rows — an assistant row followed by a
 * `role='tool'` row, a persisted turn followed by an in-flight one — which a component test
 * could only reach by building the whole panel.
 */

function onlyCard(items: TranscriptItem[]): TurnItem {
  const cards = items.filter((item): item is TurnItem => item.kind === "turns");
  expect(cards).toHaveLength(1);
  return cards[0];
}

/** The loop's own write shape: the call on the assistant row, the answer on its own row. */
function turnWithCall(
  runId: string | null = "run-1",
  id = "msg-a",
): MessageView {
  return makeMessage({
    role: "assistant",
    runId,
    id,
    parts: [
      makePart("thinking", { text: "let me look" }),
      makePart("text", { text: "checking now" }),
      makePart("tool_call", {
        id: "call_a",
        name: "read_file",
        arguments: '{"path": "notes/a.txt"}',
      }),
    ],
  });
}

function resultRow(ok: boolean, content = "hello"): MessageView {
  return makeMessage({
    role: "tool",
    runId: "run-1",
    id: "msg-t",
    parts: [
      makePart("tool_result", {
        call_id: "call_a",
        name: "read_file",
        content,
        ok,
      }),
    ],
  });
}

describe("rule 1: a tool call is one card", () => {
  it("joins the call on the assistant row with the answer on the tool row", () => {
    const items = buildTranscript([turnWithCall(), resultRow(true)], []);
    // One card, and inside it one turn — the `role='tool'` row is content, not a row.
    expect(items).toHaveLength(1);
    const card = onlyCard(items);
    expect(card.turns).toHaveLength(1);
    expect(card.turns[0].tools).toEqual([
      {
        id: "call_a",
        label: "read_file",
        state: "completed",
        args: '{"path": "notes/a.txt"}',
        result: "hello",
        chars: 5,
        code: null,
      },
    ]);
  });

  it("reads the outcome off `ok`, because that is all history stores", () => {
    const card = onlyCard(
      buildTranscript([turnWithCall(), resultRow(false, "no such file")], []),
    );
    expect(card.turns[0].tools[0].state).toBe("failed");
    expect(card.turns[0].tools[0].result).toBe("no such file");
    // The failure `code` is the event's payload, never the row's (T6.8): a reloaded card
    // says *that* it failed and leaves the why to the trace view.
    expect(card.turns[0].tools[0].code).toBeNull();
  });

  it("pairs by call id, not by position, when a turn ran two calls", () => {
    const assistant = makeMessage({
      role: "assistant",
      runId: "run-1",
      parts: [
        makePart("tool_call", { id: "call_a", name: "glob", arguments: "{}" }),
        makePart("tool_call", { id: "call_b", name: "grep", arguments: "{}" }),
      ],
    });
    // Answers arrive in the opposite order — the dispatcher is concurrent for read tools.
    const second = makeMessage({
      role: "tool",
      runId: "run-1",
      parts: [
        makePart("tool_result", {
          call_id: "call_b",
          name: "grep",
          content: "grep answer",
          ok: true,
        }),
      ],
    });
    const first = makeMessage({
      role: "tool",
      runId: "run-1",
      parts: [
        makePart("tool_result", {
          call_id: "call_a",
          name: "glob",
          content: "glob answer",
          ok: true,
        }),
      ],
    });
    const card = onlyCard(buildTranscript([assistant, second, first], []));
    expect(card.turns[0].tools.map((tool) => tool.result)).toEqual([
      "glob answer",
      "grep answer",
    ]);
  });

  it("keeps an answer whose call is off screen, on the turn that opened it", () => {
    // The truncated-history case: `HISTORY_PAGES` held a prefix, or `repair_history`
    // inserted the answer behind a row this client never read.
    const orphan = makeMessage({
      role: "tool",
      runId: "run-1",
      parts: [
        makePart("tool_result", {
          call_id: "call_z",
          name: "bash",
          content: "unmatched",
          ok: false,
        }),
      ],
    });
    const card = onlyCard(buildTranscript([turnWithCall(), orphan], []));
    expect(card.turns).toHaveLength(1);
    expect(card.turns[0].tools).toHaveLength(2);
    expect(card.turns[0].tools[1]).toEqual({
      id: "call_z",
      label: "bash",
      state: "failed",
      args: null,
      result: "unmatched",
      chars: 9,
      code: null,
    });
  });

  it("still shows an answer when the card has no turn of its own", () => {
    const card = onlyCard(buildTranscript([resultRow(true)], []));
    expect(card.turns).toHaveLength(1);
    expect(card.turns[0].text).toBe("");
    expect(card.turns[0].tools[0].result).toBe("hello");
  });
});

describe("rule 2: one user input is one card", () => {
  it("merges every row of a run, history and live alike", () => {
    const items = buildTranscript(
      [
        makeTextMessage("user", "look at a.txt", { runId: "run-1" }),
        turnWithCall(),
        resultRow(true),
        makeMessage({
          role: "assistant",
          runId: "run-1",
          id: "msg-final",
          parts: [makePart("text", { text: "it says hello" })],
        }),
      ],
      [],
    );
    expect(items.map((item) => item.kind)).toEqual(["plain", "turns"]);
    const card = onlyCard(items);
    expect(card.runId).toBe("run-1");
    expect(card.turns.map((turn) => turn.turn)).toEqual([1, 2]);
    expect(card.turns.map((turn) => turn.key)).toEqual(["msg-a", "msg-final"]);
  });

  it("numbers turns by position, which is the one label history can also produce", () => {
    const card = onlyCard(
      buildTranscript(
        [
          makeMessage({ role: "assistant", runId: "run-1", parts: [] }),
          makeMessage({ role: "assistant", runId: "run-1", parts: [] }),
        ],
        [],
      ),
    );
    expect(card.turns.map((turn) => turn.turn)).toEqual([1, 2]);
  });

  it("starts a new card when the run changes", () => {
    const items = buildTranscript(
      [
        makeTextMessage("user", "first", { runId: "run-1" }),
        turnWithCall("run-1"),
        makeTextMessage("user", "second", { runId: "run-2" }),
        turnWithCall("run-2"),
      ],
      [],
    );
    expect(items.map((item) => item.kind)).toEqual([
      "plain",
      "turns",
      "plain",
      "turns",
    ]);
  });

  it("splits one run into two cards when the reader answered back, keys them apart", () => {
    // §4's `awaiting_input`: a human-in-the-loop reply is another user row inside the *same*
    // run, so `run_id` alone is not unique. Those cards share a run and must not share a key
    // (it is also the React key), and the run's outcome is stated once, on the last one.
    const run = makeRunUi({
      status: "failed",
      error: { code: "provider_error", message: "upstream 502" },
      terminal: {
        type: "run.failed",
        status: "failed",
        turns: 2,
        messages: 3,
        totalTokens: 0,
        errorCode: "provider_error",
        notes: [],
      },
      bubbles: [],
    });
    const items = buildTranscript(
      [
        makeTextMessage("user", "do it", { runId: "run-1", id: "msg-u1" }),
        makeTextMessage("assistant", "working", {
          runId: "run-1",
          id: "msg-a1",
        }),
        makeTextMessage("user", "yes, go on", { runId: "run-1", id: "msg-u2" }),
        makeTextMessage("assistant", "done", { runId: "run-1", id: "msg-a2" }),
      ],
      [run],
    );
    expect(items.map((item) => item.kind)).toEqual([
      "plain",
      "turns",
      "plain",
      "turns",
    ]);
    const cards = items.filter(
      (item): item is TurnItem => item.kind === "turns",
    );
    expect(new Set(cards.map((card) => card.key)).size).toBe(2);
    expect(cards.map((card) => card.note)).toEqual([
      null,
      "failed: provider_error",
    ]);
  });

  it("never merges a row that belongs to no run", () => {
    const items = buildTranscript(
      [turnWithCall(null, "msg-a"), turnWithCall(null, "msg-b")],
      [],
    );
    expect(items).toHaveLength(2);
    expect(items.every((item) => item.kind === "turns")).toBe(true);
  });
});

describe("the live fold and history are one transcript", () => {
  it("renders the same card from the stream as from the persisted rows", () => {
    // The claim `MessageRow.tsx`'s header has always made: the stream is the interesting
    // case and history the boring one. Deep equality is the whole point of T6.9 — before
    // it, the terminal-frame refetch split one card into two.
    const streamed = runs(
      reduceAll(emptyChat(), [
        makeEvent({
          type: "message.started",
          payload: { turn: 1, model: "gpt-x" },
        }),
        makeEvent({ type: "thinking.delta", payload: { text: "let me look" } }),
        makeEvent({ type: "text.delta", payload: { text: "checking now" } }),
        makeEvent({
          type: "tool_call.started",
          payload: { index: 0, call_id: "call_a", name: "read_file" },
        }),
        makeEvent({
          type: "tool_call.args_delta",
          payload: { index: 0, delta: '{"path": "notes/a.txt"}' },
        }),
        makeEvent({
          type: "tool_call.completed",
          payload: {
            call_id: "call_a",
            name: "read_file",
            status: "completed",
            chars: 5,
            preview: "hello",
          },
        }),
        makeEvent({
          type: "message.completed",
          payload: { message_id: "msg-a", turn: 1, stop: "stop" },
        }),
      ]),
    );
    const persisted = buildTranscript([turnWithCall(), resultRow(true)], []);
    const live = buildTranscript([], [streamed[0]]);

    expect(live).toHaveLength(1);
    expect(onlyCard(live).turns).toHaveLength(1);
    // Same key, so the card that was live updates in place when the row lands instead of
    // remounting and collapsing what the reader had opened.
    expect(live).toEqual(persisted);
  });

  it("drops a bubble the loop already persisted, and keeps the one still in flight", () => {
    const run = makeRunUi({
      status: "running",
      terminal: null,
      bubbles: [
        makeBubbleUi({ messageId: "msg-a", text: "checking now" }),
        makeBubbleUi({
          key: "run-1:9",
          seq: 9,
          status: "open",
          text: "working",
        }),
      ],
    });
    const card = onlyCard(
      buildTranscript([turnWithCall(), resultRow(true)], [run]),
    );
    expect(card.turns.map((turn) => turn.key)).toEqual(["msg-a", "run-1:9"]);
    expect(card.turns.map((turn) => turn.streaming)).toEqual([false, true]);
    // The persisted turn keeps its paired tool answer; the open one is the live tail.
    expect(card.turns[0].tools[0].result).toBe("hello");
  });

  it("states the run's outcome once, on the card, even after every row landed", () => {
    // Regression: the outcome used to ride the last bubble, so once the refetch turned all
    // of them into history rows the note disappeared and a failed run looked completed.
    const run = makeRunUi({
      status: "failed",
      error: { code: "provider_error", message: "upstream 502" },
      terminal: {
        type: "run.failed",
        status: "failed",
        turns: 2,
        messages: 2,
        totalTokens: 0,
        errorCode: "provider_error",
        notes: [],
      },
      bubbles: [makeBubbleUi({ messageId: "msg-a" })],
    });
    const card = onlyCard(
      buildTranscript([turnWithCall(), resultRow(true)], [run]),
    );
    expect(card.note).toBe("failed: provider_error");
    expect(card.turns.map((turn) => turn.note)).toEqual([null]);
  });

  it("leaves the card note empty when the turn already explains itself", () => {
    const run = makeRunUi({
      status: "cancelled",
      terminal: {
        type: "run.cancelled",
        status: "cancelled",
        turns: 1,
        messages: 0,
        totalTokens: 0,
        errorCode: null,
        notes: [],
      },
      bubbles: [
        makeBubbleUi({
          key: "run-1:9",
          seq: 9,
          status: "aborted",
          abortedReason: "user_cancelled",
          text: "half an answer",
        }),
      ],
    });
    const card = onlyCard(buildTranscript([], [run]));
    expect(card.turns[0].note).toBe("interrupted (user_cancelled)");
    expect(card.note).toBeNull();
  });

  it("says plainly that a cancelled run was cancelled, without repeating the code", () => {
    const run = makeRunUi({
      status: "cancelled",
      terminal: {
        type: "run.cancelled",
        status: "cancelled",
        turns: 1,
        messages: 1,
        totalTokens: 0,
        errorCode: "cancelled",
        notes: [],
      },
      bubbles: [makeBubbleUi({ messageId: "msg-a" })],
    });
    expect(onlyCard(buildTranscript([turnWithCall()], [run])).note).toBe(
      "cancelled",
    );
  });
});

describe("plain rows", () => {
  it("keeps a user row and a system row out of the card, with their own text", () => {
    const items = buildTranscript(
      [
        makeTextMessage("system", "be helpful", { runId: null }),
        makeTextMessage("user", "hi", { runId: "run-1" }),
        makeTextMessage("assistant", "hello", { runId: "run-1" }),
      ],
      [],
    );
    expect(items.map((item) => item.kind)).toEqual(["plain", "plain", "turns"]);
    if (items[0].kind !== "plain" || items[1].kind !== "plain") {
      throw new Error("expected plain rows");
    }
    expect(items[0].role).toBe("system");
    expect(items[0].text).toBe("be helpful");
    expect(items[1].role).toBe("user");
  });

  it("ignores part types the row cannot carry yet", () => {
    const card = onlyCard(
      buildTranscript(
        [
          makeMessage({
            role: "assistant",
            runId: "run-1",
            parts: [
              makePart("image", { url: "x" }),
              makePart("text", { text: "only the text" }),
            ],
          }),
        ],
        [],
      ),
    );
    expect(card.turns[0].text).toBe("only the text");
    expect(card.turns[0].tools).toEqual([]);
  });

  it("holds a tool call whose answer never arrived", () => {
    // A cancelled run persisted the assistant row but no `role='tool'` row for the call it
    // never made: the card says what was asked and leaves the answer empty.
    const card = onlyCard(buildTranscript([turnWithCall()], []));
    expect(card.turns[0].tools[0]).toMatchObject({
      state: "completed",
      result: null,
      chars: null,
    });
  });
});

describe("the shape a live card arrives as", () => {
  it("carries the fold's tool state through, including a denial", () => {
    const run = makeRunUi({
      status: "running",
      terminal: null,
      bubbles: [
        makeBubbleUi({
          toolCalls: [
            makeToolCallUi({
              callId: "call_b",
              name: "write_file",
              args: '{"path":"notes/a.txt"}',
              status: "denied",
              code: "denied",
              preview: "tool write_file was not run",
              resultChars: 27,
            }),
          ],
        }),
      ],
    });
    const card = onlyCard(buildTranscript([], [run]));
    expect(card.turns[0].tools[0]).toEqual({
      id: "call_b",
      label: "write_file",
      state: "denied",
      args: '{"path":"notes/a.txt"}',
      result: "tool write_file was not run",
      chars: 27,
      code: "denied",
    });
  });

  it("treats an argument-less slot as no arguments, not as the empty string", () => {
    const run = makeRunUi({
      status: "running",
      terminal: null,
      bubbles: [makeBubbleUi({ toolCalls: [makeToolCallUi({ args: "" })] })],
    });
    expect(
      onlyCard(buildTranscript([], [run])).turns[0].tools[0].args,
    ).toBeNull();
  });
});

describe("steering notes (T8.6)", () => {
  /** The row `/threads/{id}/steer` writes: a user row, the live run's id, and the label. */
  function noteRow(id: string, text: string, runId = "run-1"): MessageView {
    return makeMessage({
      role: "user",
      id,
      runId,
      parts: [makePart("text", { text, kind: "steer" })],
    });
  }

  function plain(items: TranscriptItem[]) {
    return items.filter((item) => item.kind === "plain");
  }

  it("labels a note and says it is queued while the run is open", () => {
    const run = makeRunUi({ status: "running", terminal: null, steers: {} });
    const items = buildTranscript([noteRow("n-1", "use v2")], [run]);
    expect(plain(items)).toHaveLength(1);
    expect(items[0]).toMatchObject({
      kind: "plain",
      role: "user",
      text: "use v2",
      note: "queued — read at the next turn",
      steerOfRun: "run-1",
    });
  });

  it("says which turn read it once the frame has arrived", () => {
    const run = makeRunUi({
      status: "running",
      terminal: null,
      steers: { "n-1": 3 },
    });
    const items = buildTranscript([noteRow("n-1", "hurry")], [run]);
    expect(items[0]).toMatchObject({ note: "read at turn 3" });
  });

  it("says so when the run ended without reading it", () => {
    // The honest third state: the row exists, the run is over, and no boundary read it. A
    // panel that claimed "sent" here would be describing a delivery the server never made.
    const run = makeRunUi({
      status: "completed",
      steers: {},
      terminal: {
        type: "run.finished",
        status: "completed",
        turns: 2,
        messages: 2,
        totalTokens: null,
        errorCode: null,
        notes: [],
      },
    });
    const items = buildTranscript([noteRow("n-1", "too late")], [run]);
    expect(items[0]).toMatchObject({
      note: "not read this run — it is in the thread for the next one",
    });
  });

  it("says only that it is a note when its run is not on the stream", () => {
    // After a reload the fold may hold nothing for an old run. The row is still a note (the
    // label says so) and its position in the transcript says the rest; inventing "queued" for
    // a run that finished days ago would be a claim with no witness.
    const items = buildTranscript([noteRow("n-1", "old note", "run-old")], []);
    expect(items[0]).toMatchObject({ note: "steering note" });
  });

  it("leaves an ordinary user row unlabelled", () => {
    const run = makeRunUi({ status: "running", terminal: null });
    const items = buildTranscript(
      [makeTextMessage("user", "a question", { runId: "run-1" })],
      [run],
    );
    expect(items[0]).toMatchObject({ note: null, steerOfRun: null });
  });

  it("does not treat an assistant row carrying the label as a note", () => {
    // The label is a user-row fact. A model turn whose text part happened to carry
    // `kind: "steer"` must not gain a delivery sentence it cannot mean.
    const run = makeRunUi({ status: "running", terminal: null });
    const items = buildTranscript(
      [
        makeMessage({
          role: "assistant",
          runId: "run-1",
          parts: [makePart("text", { text: "echo", kind: "steer" })],
        }),
      ],
      [run],
    );
    expect(plain(items)).toHaveLength(0);
  });

  it("still breaks the card at a note, so the answer before it stays its own card", () => {
    // Rule 3 survives T8.6: a note is the reader speaking, and merging it into the run's card
    // would hide that the run continued *after* being interrupted.
    const run = makeRunUi({ status: "running", terminal: null, bubbles: [] });
    const items = buildTranscript(
      [
        makeTextMessage("user", "start"),
        turnWithCall("run-1", "msg-a"),
        noteRow("n-1", "left turn"),
        makeMessage({
          role: "assistant",
          runId: "run-1",
          id: "msg-b",
          parts: [makePart("text", { text: "and after" })],
        }),
      ],
      [run],
    );
    const kinds = items.map((item) => item.kind);
    expect(kinds).toEqual(["plain", "turns", "plain", "turns"]);
  });
});
