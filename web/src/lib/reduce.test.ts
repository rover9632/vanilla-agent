/**
 * Reducer tests (docs/plan.md T5.4's "reducer 有 vitest").
 *
 * The three rules in `reduce.ts`'s header are each pinned here, plus the payload
 * narrowing the UI depends on. The cases are written as *event sequences*, because
 * that is what the fold is: a stream in, a transcript out.
 */

import { beforeEach, describe, expect, it } from "vitest";

import {
  emptyChat,
  foldedRuns,
  isActiveStatus,
  isRunWaiting,
  reduce,
  reduceAll,
  runText,
  runs,
  waitingInterrupts,
  waitingKind,
} from "@/lib/reduce";
import type { ChatUiState } from "@/lib/reduce";
import { makeEvent, resetClocks } from "@/lib/testing";
import type { Event, EventType } from "@/types/generated/api";

function fold(...events: Event[]): ChatUiState {
  return reduceAll(emptyChat(), events);
}

beforeEach(() => {
  resetClocks();
});

describe("streaming an answer", () => {
  it("accumulates deltas into the open bubble and closes it on message.completed", () => {
    const state = fold(
      makeEvent({
        type: "run.started",
        payload: { model: "gpt-x", repair: [] },
      }),
      makeEvent({
        type: "message.started",
        payload: { turn: 0, model: "gpt-x" },
      }),
      makeEvent({ type: "text.delta", payload: { text: "Hel" } }),
      makeEvent({ type: "text.delta", payload: { text: "lo" } }),
      makeEvent({
        type: "message.completed",
        payload: { message_id: "m1", turn: 0, stop: "end_turn", chars: 5 },
      }),
    );
    const run = runs(state)[0];
    expect(runText(run)).toBe("Hello");
    expect(run.bubbles).toHaveLength(1);
    expect(run.bubbles[0].status).toBe("completed");
    expect(run.bubbles[0].messageId).toBe("m1");
    expect(run.bubbles[0].stopReason).toBe("end_turn");
    expect(run.bubbles[0].implicit).toBe(false);
    // `run.started` is the only frame that says "running" on the ui stream (run.status
    // is internal-visibility, §7), and no terminal frame has arrived yet.
    expect(run.status).toBe("running");
    expect(run.terminal).toBeNull();
  });

  it("keeps thinking text beside the answer, never inside it", () => {
    const state = fold(
      makeEvent({ type: "message.started", payload: { turn: 0 } }),
      makeEvent({ type: "thinking.delta", payload: { text: "hm" } }),
      makeEvent({ type: "text.delta", payload: { text: "yes" } }),
      makeEvent({ type: "thinking.delta", payload: { text: "…" } }),
    );
    const bubble = runs(state)[0].bubbles[0];
    expect(bubble.text).toBe("yes");
    expect(bubble.thinking).toBe("hm…");
  });

  it("opens a second bubble for a second turn of the same run", () => {
    const state = fold(
      makeEvent({ type: "message.started", payload: { turn: 0 } }),
      makeEvent({ type: "text.delta", payload: { text: "first" } }),
      makeEvent({
        type: "message.completed",
        payload: { message_id: "m1", turn: 0 },
      }),
      makeEvent({ type: "message.started", payload: { turn: 1 } }),
      makeEvent({ type: "text.delta", payload: { text: "second" } }),
      makeEvent({
        type: "message.completed",
        payload: { message_id: "m2", turn: 1 },
      }),
    );
    const run = runs(state)[0];
    expect(run.bubbles.map((b) => b.text)).toEqual(["first", "second"]);
    expect(run.bubbles.map((b) => b.messageId)).toEqual(["m1", "m2"]);
  });
});

describe("replay and resume", () => {
  it("ignores a frame whose (run_id, seq) was already applied", () => {
    const started = makeEvent({
      type: "message.started",
      payload: { turn: 0 },
      seq: 1,
      cursor: 10,
    });
    const delta = makeEvent({
      type: "text.delta",
      payload: { text: "abc" },
      seq: 2,
      cursor: 11,
    });
    const once = fold(started, delta);
    // Re-delivering the same row is a no-op down to object identity, so React skips it.
    const twice = reduce(reduce(once, started), delta);
    expect(twice).toBe(once);
    expect(runText(runs(once)[0])).toBe("abc");
  });

  it("replays a whole prefix without doubling any character", () => {
    const events = [
      makeEvent({
        type: "run.started",
        payload: { model: "gpt-x", repair: [] },
      }),
      makeEvent({ type: "message.started", payload: { turn: 0 } }),
      makeEvent({
        type: "message.completed",
        payload: { message_id: "m1", stop: "end_turn" },
      }),
      makeEvent({
        type: "run.finished",
        payload: { status: "completed", turns: 1 },
      }),
    ];
    const once = fold(...events);
    const twice = fold(...events, ...events);
    expect(runText(runs(twice)[0])).toBe(runText(runs(once)[0]));
    expect(runs(twice)[0].bubbles).toHaveLength(1);
    expect(twice.cursor).toBe(once.cursor);
  });

  it("still renders text when the stream was joined after message.started", () => {
    // A reload resumes with ?after= above the frame that opened the bubble (rule 3): the
    // characters must land somewhere, and "somewhere" is an implicit bubble.
    const state = fold(
      makeEvent({
        type: "text.delta",
        payload: { text: "tail of the " },
        seq: 4,
        cursor: 44,
      }),
      makeEvent({
        type: "text.delta",
        payload: { text: "answer" },
        seq: 5,
        cursor: 45,
      }),
    );
    const run = runs(state)[0];
    expect(runText(run)).toBe("tail of the answer");
    expect(run.bubbles[0].implicit).toBe(true);
    expect(run.bubbles[0].turn).toBeNull();
    expect(run.status).toBe("unknown");
    // Joining late is not a gap: frames before the resume point were chosen, not lost.
    expect(run.gap).toBe(false);
  });

  it("flags a hole between frames of a run it saw start", () => {
    const state = fold(
      makeEvent({
        type: "run.started",
        payload: { model: "m" },
        seq: 1,
        cursor: 1,
      }),
      makeEvent({
        type: "message.started",
        payload: { turn: 0 },
        seq: 2,
        cursor: 2,
      }),
      makeEvent({
        type: "text.delta",
        payload: { text: "x" },
        seq: 5,
        cursor: 5,
      }),
    );
    expect(runs(state)[0].gap).toBe(true);
  });
});

describe("the aborted-bubble rule (§4, handed here by T4.5/T5.1)", () => {
  it("closes an open bubble as aborted when the run fails without message.completed", () => {
    const state = fold(
      makeEvent({ type: "run.started", payload: { model: "m" } }),
      makeEvent({ type: "message.started", payload: { turn: 0 } }),
      makeEvent({ type: "text.delta", payload: { text: "partial" } }),
      makeEvent({
        type: "run.failed",
        payload: {
          status: "failed",
          turns: 1,
          messages: 0,
          total_tokens: 9,
          chars: 7,
          notes: [],
          error_code: "provider_error",
        },
      }),
    );
    const run = runs(state)[0];
    expect(run.terminal?.status).toBe("failed");
    expect(run.bubbles[0].status).toBe("aborted");
    expect(run.bubbles[0].abortedReason).toBe("provider_error");
    // The streamed characters stay visible: a half answer is still what the user saw.
    expect(runText(run)).toBe("partial");
  });

  it("closes an implicit bubble too — the supervisor's terminal frame has no pair", () => {
    // `reclaim_dangling` writes the row and publishes the event with no loop anywhere
    // behind it, so nothing can emit message.completed (T5.1's supervisor-only case).
    const state = fold(
      makeEvent({
        type: "text.delta",
        payload: { text: "orphan" },
        seq: 3,
        cursor: 30,
      }),
      makeEvent({
        type: "run.cancelled",
        payload: { status: "cancelled", turns: 0, notes: [] },
        seq: 9,
        cursor: 39,
      }),
    );
    const run = runs(state)[0];
    expect(run.bubbles).toHaveLength(1);
    expect(run.bubbles[0].status).toBe("aborted");
    expect(run.bubbles[0].abortedReason).toBe("cancelled");
  });

  it("leaves a completed bubble completed when the pair did arrive", () => {
    const state = fold(
      makeEvent({ type: "message.started", payload: { turn: 0 } }),
      makeEvent({ type: "text.delta", payload: { text: "done" } }),
      makeEvent({ type: "message.completed", payload: { message_id: "m1" } }),
      makeEvent({
        type: "run.finished",
        payload: { status: "completed", turns: 1 },
      }),
    );
    const run = runs(state)[0];
    expect(run.bubbles[0].status).toBe("completed");
    expect(run.bubbles[0].abortedReason).toBeNull();
    expect(isActiveStatus(run.terminal?.status ?? "")).toBe(false);
  });

  it("honours the loop's own aborted close, which carries a reason and no message id", () => {
    const state = fold(
      makeEvent({ type: "message.started", payload: { turn: 0 } }),
      makeEvent({
        type: "message.completed",
        payload: { status: "aborted", turn: 1, reason: "cancelled" },
      }),
      makeEvent({ type: "run.cancelled", payload: { status: "cancelled" } }),
    );
    const bubble = runs(state)[0].bubbles[0];
    expect(bubble.status).toBe("aborted");
    expect(bubble.messageId).toBeNull();
    expect(bubble.abortedReason).toBe("cancelled");
  });
});

describe("tool calls (§4's tool_call vocabulary)", () => {
  it("assembles args by index as text and closes the card on completion", () => {
    const state = fold(
      makeEvent({ type: "message.started", payload: { turn: 0 } }),
      makeEvent({
        type: "tool_call.started",
        payload: { index: 0, call_id: "call_a", name: "read_file" },
      }),
      makeEvent({
        type: "tool_call.args_delta",
        payload: { index: 0, delta: '{"path":' },
      }),
      makeEvent({
        type: "tool_call.args_delta",
        payload: { index: 0, delta: '"a"}' },
      }),
      makeEvent({
        type: "tool_call.completed",
        payload: { call_id: "call_a", name: "read_file", chars: 120 },
      }),
    );
    const card = runs(state)[0].bubbles[0].toolCalls[0];
    expect(card.args).toBe('{"path":"a"}');
    expect(card.status).toBe("completed");
    expect(card.resultChars).toBe(120);
  });

  it("marks a failed call failed without inventing a result", () => {
    const state = fold(
      makeEvent({ type: "message.started", payload: { turn: 0 } }),
      makeEvent({
        type: "tool_call.started",
        payload: { index: 0, call_id: "call_a", name: "bash" },
      }),
      makeEvent({
        type: "tool_call.failed",
        payload: { call_id: "call_a", name: "bash", chars: 42 },
      }),
    );
    const card = runs(state)[0].bubbles[0].toolCalls[0];
    expect(card.status).toBe("failed");
    expect(card.resultChars).toBe(42);
  });

  it("keeps a denial distinct from a failure (T6.8's status/code)", () => {
    // There is no `tool_call.denied` event — the vocabulary is frozen (§6.2) — so a
    // denial arrives as `tool_call.failed` with a `status` that says otherwise. Folding
    // on the event type would render "a rule stopped this" as "this broke".
    const state = fold(
      makeEvent({ type: "message.started", payload: { turn: 0 } }),
      makeEvent({
        type: "tool_call.started",
        payload: { index: 0, call_id: "call_a", name: "bash" },
      }),
      makeEvent({
        type: "tool_call.failed",
        payload: {
          call_id: "call_a",
          name: "bash",
          status: "denied",
          code: "denied",
          chars: 60,
          preview: "tool bash was not run: a permission rule denies it",
          artifact_id: null,
        },
      }),
    );
    const card = runs(state)[0].bubbles[0].toolCalls[0];
    expect(card.status).toBe("denied");
    expect(card.code).toBe("denied");
    expect(card.preview).toContain("permission rule");
    expect(card.artifactId).toBeNull();
  });

  it("carries the preview and its bound so a cut result says so", () => {
    const state = fold(
      makeEvent({ type: "message.started", payload: { turn: 0 } }),
      makeEvent({
        type: "tool_call.started",
        payload: { index: 0, call_id: "call_a", name: "read_file" },
      }),
      makeEvent({
        type: "tool_call.completed",
        payload: {
          call_id: "call_a",
          name: "read_file",
          status: "completed",
          code: null,
          chars: 41902,
          preview: "line 1 of many",
          artifact_id: "art_1",
        },
      }),
    );
    const card = runs(state)[0].bubbles[0].toolCalls[0];
    expect(card.preview).toBe("line 1 of many");
    expect(card.resultChars).toBe(41902);
    expect(card.artifactId).toBe("art_1");
    expect(card.resultChars).toBeGreaterThan(card.preview!.length);
  });

  it("fills in a card whose identity arrived after the slot opened", () => {
    // A gateway may open a slot with an argument fragment and send `call_id`/`name`
    // later; the loop then re-emits `started` for the same index. Merging is what lets
    // the later outcome frame find the card by id at all.
    const state = fold(
      makeEvent({ type: "message.started", payload: { turn: 0 } }),
      makeEvent({ type: "tool_call.started", payload: { index: 0 } }),
      makeEvent({
        type: "tool_call.args_delta",
        payload: { index: 0, delta: "{}" },
      }),
      makeEvent({
        type: "tool_call.started",
        payload: { index: 0, call_id: "call_late", name: "glob" },
      }),
      makeEvent({
        type: "tool_call.completed",
        payload: {
          call_id: "call_late",
          name: "glob",
          status: "completed",
          code: null,
          chars: 8,
          preview: "a.txt\n",
          artifact_id: null,
        },
      }),
    );
    const cards = runs(state)[0].bubbles[0].toolCalls;
    expect(cards).toHaveLength(1);
    expect(cards[0].name).toBe("glob");
    expect(cards[0].callId).toBe("call_late");
    expect(cards[0].args).toBe("{}");
    expect(cards[0].status).toBe("completed");
  });

  it("keeps a card it only saw args for, with the name unknown", () => {
    // Resume above the announcement frame: better a card with a blank name than text
    // thrown away.
    const state = fold(
      makeEvent({
        type: "tool_call.args_delta",
        payload: { index: 0, delta: "{}" },
        seq: 7,
        cursor: 70,
      }),
    );
    const run = runs(state)[0];
    expect(run.bubbles[0].implicit).toBe(true);
    expect(run.bubbles[0].toolCalls[0].name).toBeNull();
    expect(run.bubbles[0].toolCalls[0].args).toBe("{}");
  });
});

describe("run facts", () => {
  it("treats usage as a replacement, not an accumulation", () => {
    const state = fold(
      makeEvent({ type: "run.started", payload: { model: "m" } }),
      makeEvent({
        type: "usage",
        payload: {
          input_tokens: 100,
          output_tokens: 20,
          cache_read_tokens: 0,
          cache_write_tokens: 0,
          total_tokens: 120,
        },
      }),
      makeEvent({
        type: "usage",
        payload: {
          input_tokens: 140,
          output_tokens: 60,
          cache_read_tokens: 10,
          cache_write_tokens: 5,
          total_tokens: 215,
        },
      }),
    );
    // §4: UsageDelta is "absolute totals for this request", so the last frame is the
    // latest word. Summing them would show the user a bill the provider never sent.
    expect(runs(state)[0].usage).toEqual({
      inputTokens: 140,
      outputTokens: 60,
      cacheReadTokens: 10,
      cacheWriteTokens: 5,
      totalTokens: 215,
    });
  });

  it("carries the error signal that follows a failed terminal frame", () => {
    const state = fold(
      makeEvent({
        type: "run.failed",
        payload: { status: "failed", error_code: "max_turns_exceeded" },
      }),
      makeEvent({
        type: "error",
        payload: {
          code: "max_turns_exceeded",
          message: "turn budget exhausted",
          turns: 4,
        },
      }),
    );
    const run = runs(state)[0];
    expect(run.error).toEqual({
      code: "max_turns_exceeded",
      message: "turn budget exhausted",
    });
    expect(run.terminal?.errorCode).toBe("max_turns_exceeded");
  });

  it("uses the event type when a terminal frame's status field is foreign", () => {
    const state = fold(
      makeEvent({ type: "run.cancelled", payload: { status: "cancelling" } }),
    );
    // §4 froze six statuses and no `cancelling`; a payload that names another one is a
    // producer bug, and the event type is the better witness.
    expect(runs(state)[0].status).toBe("cancelled");
  });

  it("applies the internal run.status frame when a caller reads it from /runs", () => {
    const state = fold(
      makeEvent({ type: "run.started", payload: { model: "m" } }),
      makeEvent({ type: "run.status", payload: { status: "awaiting_input" } }),
    );
    expect(runs(state)[0].status).toBe("awaiting_input");
    expect(isActiveStatus("awaiting_input")).toBe(true);
  });

  it("records event types this build does not model instead of dropping them", () => {
    const state = fold(
      makeEvent({ type: "message.started", payload: { turn: 0 } }),
      makeEvent({ type: "text.delta", payload: { text: "hi" } }),
      // M7/M8 vocabulary: a client built before those milestones must still show the
      // answer, and must not pretend the frame never happened.
      makeEvent({
        type: "permission.requested",
        payload: { interrupt_id: "i1" },
      }),
      makeEvent({
        type: "permission.requested",
        payload: { interrupt_id: "i2" },
      }),
      makeEvent({ type: "run.finished", payload: { status: "completed" } }),
    );
    const run = runs(state)[0];
    expect(runText(run)).toBe("hi");
    expect(run.ignored["permission.requested"]).toBe(2);
  });

  it("ignores a durable heartbeat frame", () => {
    const state = fold(
      makeEvent({ type: "message.started", payload: { turn: 0 } }),
      makeEvent({ type: "text.delta", payload: { text: "hi" } }),
      makeEvent({ type: "heartbeat", payload: {} }),
    );
    expect(runText(runs(state)[0])).toBe("hi");
    expect(runs(state)[0].bubbles[0].status).toBe("open");
  });
});

describe("several runs on one thread stream", () => {
  it("keeps each run's text separate and the first-seen order", () => {
    const state = fold(
      makeEvent({
        runId: "run-a",
        type: "message.started",
        payload: { turn: 0 },
      }),
      makeEvent({
        runId: "run-b",
        type: "message.started",
        payload: { turn: 0 },
      }),
      makeEvent({ runId: "run-a", type: "text.delta", payload: { text: "A" } }),
      makeEvent({ runId: "run-b", type: "text.delta", payload: { text: "B" } }),
      makeEvent({ runId: "run-a", type: "text.delta", payload: { text: "!" } }),
    );
    expect(runs(state).map((r) => r.runId)).toEqual(["run-a", "run-b"]);
    expect(runs(state).map(runText)).toEqual(["A!", "B"]);
  });

  it("dedupes per run, so one run's high-water mark cannot hide another's", () => {
    const shared = makeEvent({
      runId: "run-a",
      type: "text.delta",
      payload: { text: "A" },
      seq: 3,
      cursor: 3,
    });
    const other = makeEvent({
      runId: "run-b",
      type: "text.delta",
      payload: { text: "B" },
      // Lower seq than run-a's, higher cursor: seq is run-local (§4), so this is a new
      // frame for run-b and must not be swallowed by run-a's mark.
      seq: 1,
      cursor: 4,
    });
    const state = fold(shared, other, shared);
    expect(runs(state).map(runText)).toEqual(["A", "B"]);
  });
});

describe("folding a HITL wait (T8.5)", () => {
  // The frames are folded, not rendered: the card's *content* comes from the queue read
  // (`GET /interrupts`), because boot expires pending rows without writing any event at all
  // (T8.1). What the stream has to answer is "is this run parked, and on what kind".
  it("marks a run as parked on an approval and stops counting the frame as ignored", () => {
    const state = fold(
      makeEvent({ type: "run.started", payload: { model: "gpt-x" } }),
      makeEvent({ type: "message.started", payload: { turn: 1 } }),
      makeEvent({
        type: "interrupt.raised",
        payload: {
          interrupt_id: "int-1",
          type: "permission",
          prompt: { tool: "bash" },
        },
      }),
    );
    const run = runs(state)[0];
    expect(isRunWaiting(run)).toBe(true);
    expect(waitingInterrupts(run).map((entry) => entry.type)).toEqual([
      "permission",
    ]);
    expect(run.ignored["interrupt.raised"]).toBeUndefined();
  });

  it("closes the wait on resolved, expired or cancelled — all three borrow the same frame", () => {
    for (const status of ["resolved", "expired", "cancelled"] as const) {
      const state = fold(
        makeEvent({
          type: "interrupt.raised",
          payload: { interrupt_id: "int-1", type: "question", prompt: {} },
        }),
        makeEvent({
          type: "interrupt.resolved",
          payload: { interrupt_id: "int-1", status, response: null },
        }),
      );
      const run = runs(state)[0];
      expect(run.interrupts["int-1"]).toEqual({
        id: "int-1",
        type: "question",
        status,
      });
      expect(isRunWaiting(run)).toBe(false);
    }
  });

  it("keeps a resolved frame whose raised half was above the resume cursor", () => {
    // A stream joined mid-run (`?after=` past the raised frame) still learns the wait ended.
    // The kind is genuinely unknown, and the fold says so rather than defaulting one.
    const state = fold(
      makeEvent({
        type: "interrupt.resolved",
        payload: { interrupt_id: "int-9", status: "expired", response: null },
      }),
    );
    expect(runs(state)[0].interrupts["int-9"]).toEqual({
      id: "int-9",
      type: null,
      status: "expired",
    });
  });

  it("treats an unmodelled status as the ending the frame's own name states", () => {
    const state = fold(
      makeEvent({
        type: "interrupt.raised",
        payload: { interrupt_id: "int-1", type: "plan_approval", prompt: {} },
      }),
      makeEvent({
        type: "interrupt.resolved",
        payload: { interrupt_id: "int-1", status: "void", response: null },
      }),
    );
    expect(runs(state)[0].interrupts["int-1"].status).toBe("resolved");
    expect(isRunWaiting(runs(state)[0])).toBe(false);
  });

  it("ignores a frame with no interrupt id instead of inventing a key", () => {
    const state = fold(
      makeEvent({ type: "message.started", payload: { turn: 1 } }),
      makeEvent({ type: "interrupt.raised", payload: { type: "permission" } }),
    );
    expect(waitingInterrupts(runs(state)[0])).toEqual([]);
  });

  it("names the kind the panel is waiting on, across runs, first parked wins", () => {
    const state = fold(
      makeEvent({
        runId: "run-a",
        type: "interrupt.raised",
        payload: { interrupt_id: "int-1", type: "question", prompt: {} },
      }),
      makeEvent({
        runId: "run-b",
        type: "interrupt.raised",
        payload: { interrupt_id: "int-2", type: "plan_approval", prompt: {} },
      }),
    );
    expect(waitingKind(runs(state))).toBe("question");
  });

  it("is replay-idempotent: a re-sent raised frame leaves one entry", () => {
    const raised = makeEvent({
      type: "interrupt.raised",
      payload: { interrupt_id: "int-1", type: "permission", prompt: {} },
      seq: 5,
      cursor: 5,
    });
    const state = fold(
      makeEvent({
        type: "run.started",
        payload: { model: "gpt-x" },
        seq: 1,
        cursor: 1,
      }),
      raised,
      raised,
    );
    expect(Object.keys(runs(state)[0].interrupts)).toEqual(["int-1"]);
  });

  it("leaves a parked wait open at the terminal frame (the run ended, the row may not have)", () => {
    // T8.3's documented zombie: a call that settled by another route can leave its wait
    // pending. The fold keeps it — the card then says "this run has already ended", which is
    // a truer sentence than silently clearing a wait the queue still lists.
    const state = fold(
      makeEvent({ type: "run.started", payload: { model: "gpt-x" } }),
      makeEvent({
        type: "interrupt.raised",
        payload: { interrupt_id: "int-1", type: "permission", prompt: {} },
      }),
      makeEvent({ type: "run.cancelled", payload: { status: "cancelled" } }),
    );
    const run = runs(state)[0];
    expect(run.terminal?.status).toBe("cancelled");
    expect(isRunWaiting(run)).toBe(true);
    expect(waitingKind([run])).toBe("permission");
  });
});

describe("folding a steering note (T8.6)", () => {
  it("marks the rows the run read, with the turn that carried them", () => {
    const state = fold(
      makeEvent({ type: "run.started", payload: { model: "gpt-x" } }),
      makeEvent({
        type: "message.steered",
        payload: { turn: 3, message_ids: ["n-1", "n-2"], chars: 24 },
      }),
    );
    expect(runs(state)[0].steers).toEqual({ "n-1": 3, "n-2": 3 });
  });

  it("keeps earlier injections when a later boundary reads more notes", () => {
    // Two boundaries, two frames: a note is read once and stays read. Overwriting the whole
    // map with the newest frame would mark the first note unread again, and the row would
    // claim it is still waiting.
    const state = fold(
      makeEvent({ type: "run.started", payload: { model: "gpt-x" } }),
      makeEvent({
        type: "message.steered",
        payload: { turn: 2, message_ids: ["n-1"], chars: 5 },
      }),
      makeEvent({
        type: "message.steered",
        payload: { turn: 4, message_ids: ["n-2"], chars: 5 },
      }),
    );
    expect(runs(state)[0].steers).toEqual({ "n-1": 2, "n-2": 4 });
  });

  it("is idempotent under a replay of the same frame", () => {
    const frame = makeEvent({
      type: "message.steered",
      payload: { turn: 2, message_ids: ["n-1"], chars: 5 },
      seq: 7,
      cursor: 7,
    });
    const state = fold(
      makeEvent({
        type: "run.started",
        payload: { model: "gpt-x" },
        seq: 1,
        cursor: 1,
      }),
      frame,
      frame,
    );
    expect(runs(state)[0].steers).toEqual({ "n-1": 2 });
  });

  it("counts a frame that names no row instead of claiming a read", () => {
    // An empty `message_ids` is a wire violation (the producer requires one), and the fold
    // must not turn it into "these notes were read" — there is nothing to mark, and silently
    // dropping the frame would hide that the server said something unreadable.
    const state = fold(
      makeEvent({ type: "run.started", payload: { model: "gpt-x" } }),
      makeEvent({
        type: "message.steered",
        payload: { turn: 2, message_ids: [] },
      }),
    );
    expect(runs(state)[0].steers).toEqual({});
    expect(runs(state)[0].ignored["message.steered"]).toBe(1);
  });

  it("survives the terminal frame: a read note stays read after the run ends", () => {
    const state = fold(
      makeEvent({ type: "run.started", payload: { model: "gpt-x" } }),
      makeEvent({
        type: "message.steered",
        payload: { turn: 2, message_ids: ["n-1"], chars: 5 },
      }),
      makeEvent({ type: "run.finished", payload: { status: "completed" } }),
    );
    expect(runs(state)[0].terminal?.status).toBe("completed");
    expect(runs(state)[0].steers["n-1"]).toBe(2);
  });

  it("does not invent a bubble for a note", () => {
    // The frame arrives between turns. If it opened or closed a bubble, the streamed answer
    // would gain a phantom message that never existed — and after the refetch, disappear.
    const state = fold(
      makeEvent({ type: "run.started", payload: { model: "gpt-x" } }),
      makeEvent({ type: "text.delta", payload: { text: "half" } }),
      makeEvent({
        type: "message.steered",
        payload: { turn: 1, message_ids: ["n-1"], chars: 5 },
      }),
      makeEvent({ type: "text.delta", payload: { text: " answer" } }),
    );
    const run = runs(state)[0];
    expect(run.bubbles).toHaveLength(1);
    expect(runText(run)).toBe("half answer");
  });
});

describe("folding a delegation (T10.3)", () => {
  // Since T10.3 one `?run_id=` stream carries two runs' frames: the run the client bound to,
  // and the run that run delegated to (those carry `source_run_id`). The fold must keep the
  // child's facts without letting its inner monologue into the conversation.

  const parent = (
    seq: number,
    type: EventType,
    payload: Record<string, unknown>,
  ) => makeEvent({ runId: "root", seq, type, payload });
  const child = (
    seq: number,
    type: EventType,
    payload: Record<string, unknown>,
  ) =>
    makeEvent({
      runId: "child",
      sourceRunId: "root",
      seq,
      type,
      payload,
    });

  it("keeps a delegated run out of the transcript and in the fold", () => {
    const state = fold(
      parent(1, "run.started", { model: "gpt-x" }),
      parent(2, "message.started", { turn: 0 }),
      parent(3, "subagent.started", {
        run_id: "child",
        agent: "reader",
        call_id: "call-1",
        depth: 1,
        max_turns: 10,
        deadline_s: 120,
      }),
      child(1, "run.started", { model: "gpt-x" }),
      child(2, "message.started", { turn: 0 }),
      child(3, "text.delta", { text: "the subagent's own words" }),
      parent(4, "text.delta", { text: "the answer" }),
    );
    // The transcript is the conversation: the parent's bubble only.
    expect(runs(state).map((r) => r.runId)).toEqual(["root"]);
    expect(runText(runs(state)[0])).toBe("the answer");
    // The fold knows the child exists, and knows whose it is — the approval tray joins on
    // this set, so a child's wait has to be findable here.
    expect(foldedRuns(state).map((r) => r.runId)).toEqual(["root", "child"]);
    expect(foldedRuns(state)[1].parentRunId).toBe("root");
    expect(runText(foldedRuns(state)[1])).toBe("the subagent's own words");
    expect(foldedRuns(state)[0].parentRunId).toBeNull();
  });

  it("records the delegation on the parent, then closes it", () => {
    const state = fold(
      parent(1, "subagent.started", {
        run_id: "child",
        agent: "reader",
        call_id: "call-1",
        depth: 1,
        max_turns: 10,
        deadline_s: 120,
      }),
      parent(2, "subagent.finished", {
        run_id: "child",
        agent: "reader",
        status: "completed",
        code: null,
        turns: 3,
        total_tokens: 900,
        waited_ms: 0,
      }),
    );
    expect(runs(state)[0].delegations.child).toEqual({
      runId: "child",
      agent: "reader",
      callId: "call-1",
      depth: 1,
      status: "completed",
      code: null,
    });
  });

  it("closes a delegation it never saw open, and never guesses an ending", () => {
    const orphan = fold(
      parent(1, "subagent.finished", {
        run_id: "child",
        agent: "reader",
        status: "timeout",
        code: "spawn_timeout",
        turns: 0,
        total_tokens: 0,
        waited_ms: 45000,
      }),
    );
    expect(orphan.runs.child).toBeUndefined();
    expect(orphan.runs.root.delegations.child).toEqual({
      runId: "child",
      agent: "reader",
      callId: null,
      depth: 1,
      status: "timeout",
      code: "spawn_timeout",
    });
    // A status this build does not know leaves an *opened* card running rather than inventing
    // an ending for it; the `failed` default above is only for a delegation with nothing to
    // inherit, where "it ended somehow" is the least untruthful reading.
    const foreign = fold(
      parent(1, "subagent.started", {
        run_id: "child",
        agent: "reader",
        depth: 1,
      }),
      parent(2, "subagent.finished", {
        run_id: "child",
        agent: "reader",
        status: "paused",
      }),
    );
    expect(foreign.runs.root.delegations.child.status).toBe("running");
    expect(foreign.runs.root.ignored).toEqual({});
  });

  it("does not let a child's terminal frame end the parent's fold", () => {
    const state = fold(
      parent(1, "run.started", { model: "gpt-x" }),
      child(1, "run.started", { model: "gpt-x" }),
      child(2, "run.finished", { turns: 2, messages: 1 }),
      parent(2, "text.delta", { text: "still writing" }),
    );
    // Rule 2 (terminal closes an open bubble) applies to each run on its own frames.
    expect(runs(state)[0].status).toBe("running");
    expect(runs(state)[0].terminal).toBeNull();
    expect(runText(runs(state)[0])).toBe("still writing");
    expect(foldedRuns(state)[1].status).toBe("completed");
  });

  it("keeps a delegated run's own cancel as its own, not the parent's", () => {
    const state = fold(
      parent(1, "run.started", { model: "gpt-x" }),
      child(1, "run.cancelled", {}),
    );
    expect(runs(state)[0].status).toBe("running");
    expect(foldedRuns(state)[1].status).toBe("cancelled");
  });

  // T10.4a: rule 2's second half. A tool card is closed by its own outcome frame; when
  // that frame is *lost* (a dropped append, a replay gap), the run's terminal frame must
  // still settle it — a card reading "running" under a finished run is the stuck-task
  // symptom this whole block fixes. Scoped to the run that ended.
  it("settles an orphaned streaming tool card at the run's terminal frame", () => {
    const state = fold(
      parent(1, "run.started", { model: "gpt-x" }),
      parent(2, "message.started", { turn: 0 }),
      parent(3, "tool_call.started", {
        index: 0,
        call_id: "call-task",
        name: "task",
      }),
      // ... and NO `tool_call.completed` frame ever: the run just ends.
      parent(4, "run.finished", { status: "completed" }),
    );
    const card = runs(state)[0].bubbles[0].toolCalls[0];
    expect(card.status).toBe("completed");
  });

  it("settles open cards inside CLOSED bubbles too, and maps the terminal's kind", () => {
    // The realistic lost-frame shape: the turn's message row persisted (bubble closed)
    // while the tool's outcome frame did not arrive.
    const cancelled = fold(
      parent(1, "run.started", { model: "gpt-x" }),
      parent(2, "message.started", { turn: 0 }),
      parent(3, "tool_call.started", {
        index: 0,
        call_id: "call-x",
        name: "task",
      }),
      parent(4, "message.completed", { status: "ok", message_id: "m1" }),
      parent(5, "run.cancelled", { status: "cancelled" }),
    );
    const open = cancelled.runs["root"].bubbles[0].toolCalls[0];
    expect(open.status).toBe("cancelled");

    const failed = fold(
      parent(1, "run.started", { model: "gpt-x" }),
      parent(2, "tool_call.started", {
        index: 0,
        call_id: "call-x",
        name: "bash",
      }),
      parent(3, "run.failed", { status: "failed" }),
    );
    expect(failed.runs["root"].bubbles[0].toolCalls[0].status).toBe("failed");
  });

  it("does not settle a still-live sibling run's cards from the parent's terminal", () => {
    const state = fold(
      parent(1, "run.started", { model: "gpt-x" }),
      parent(2, "tool_call.started", {
        index: 0,
        call_id: "call-task",
        name: "task",
      }),
      child(1, "run.started", { model: "gpt-x" }),
      child(2, "message.started", { turn: 0 }),
      child(3, "tool_call.started", {
        index: 0,
        call_id: "call-k",
        name: "grep",
      }),
      // The parent ends (its own outcome frame lost); the child keeps working.
      parent(4, "run.finished", { status: "completed" }),
    );
    expect(runs(state)[0].bubbles[0].toolCalls[0].status).toBe("completed");
    const kid = foldedRuns(state).find((r) => r.runId === "child");
    expect(kid?.bubbles[0].toolCalls[0].status).toBe("streaming");
  });
});
