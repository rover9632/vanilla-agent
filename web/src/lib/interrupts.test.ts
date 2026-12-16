/**
 * The approval store and its narrowing (docs/plan.md §9 T8.5's "vitest（store 状态迁移）").
 *
 * Two halves, and the split is the point: the *narrowing* half pins §13-D6 structurally
 * (a card is built from declared fields, so a `rule_source` the server never sends — or one
 * a future server adds by mistake — has nowhere to land), and the *transition* half pins the
 * queue as a state machine a test can drive without a clock, a DOM, or a fetch.
 *
 * The clock is always an argument (`now`), never read from the environment: every interesting
 * assertion here is about a deadline.
 */

import { beforeEach, describe, expect, it } from "vitest";

import {
  badge,
  beginResolve,
  clearOutcome,
  classifyRejection,
  deadlineLabel,
  deliveredSentence,
  dismissCard,
  emptyQueue,
  expireOverdue,
  expiredSentence,
  hiddenCount,
  isOverdue,
  knownRunIds,
  mergeFailure,
  mergePage,
  outcomesFor,
  parkedCall,
  pendingFor,
  elicitationBody,
  permissionBody,
  planBody,
  questionBody,
  remainingMs,
  resolveDelivered,
  resolveRejected,
  restoreCard,
  restoreCards,
  resumeReasonSentence,
  sortedPending,
  waitingRunIds,
  cardFor,
  type QueueState,
} from "@/lib/interrupts";
import type { InterruptInit } from "@/lib/testing";
import type { Interrupt } from "@/types/generated/api";
import {
  makeBubbleUi,
  makeInterrupt,
  makeInterruptPage,
  makeResolveResponse,
  makeRunUi,
  makeTextMessage,
  makeToolCallUi,
  resetClocks,
} from "@/lib/testing";

beforeEach(() => {
  // The fixture clocks advance per row, so two `it`s cannot inherit each other's numbering.
  resetClocks();
});

/**
 * A permission row whose prompt is the one `hitl/prompts.py::permission_prompt` emits.
 *
 * Two argument slots, because the two kinds of override are different facts: `prompt` keys
 * change what the *engine asked*, `init` keys change the row (id, run, deadlines).
 */
function permissionRow(
  prompt: Record<string, unknown> = {},
  init: InterruptInit = {},
): Interrupt {
  return makeInterrupt({
    ...init,
    prompt: {
      tool: "bash",
      kind: "exec",
      target: "git push origin main",
      mode: "default",
      reason:
        "a configuration rule requires approval (pattern 'bash *'; note: shell runs in the sandbox)",
      grant_pattern: "bash *",
      scopes: ["once", "session"],
      ...prompt,
    },
  });
}

const NOW = Date.parse("1970-01-01T00:30:00.000Z");

describe("narrowing a prompt into a card", () => {
  it("reads a permission prompt field by field", () => {
    const card = cardFor(permissionRow());
    expect(card).toEqual({
      kind: "permission",
      type: "permission",
      tool: "bash",
      toolKind: "exec",
      target: "git push origin main",
      mode: "default",
      reason:
        "a configuration rule requires approval (pattern 'bash *'; note: shell runs in the sandbox)",
      grantPattern: "bash *",
      scopes: ["once", "session"],
    });
  });

  it("keeps a null target (a tool that declares no permission principal)", () => {
    const card = cardFor(permissionRow({ target: null }));
    expect(card.kind === "permission" && card.target).toBeNull();
  });

  it("cannot carry configuration identity, whatever the row contains (§13-D6)", () => {
    // The adversarial shape: a server that *did* leak the rule's file, line, index and a
    // paste-able YAML fragment. There is no field on a card that could hold any of it, and
    // the assertion is on the serialised card — a `toEqual` on declared keys would pass even
    // if the reader ever grew a spread.
    const row = permissionRow({
      rule_source: "config/permissions.yaml:14#3",
      file: "permissions.yaml",
      line: 14,
      suggested_rule_yaml: "- effect: allow\n  pattern: bash *",
      config_path: "/etc/vanilla/permissions.yaml",
    });
    const card = cardFor(row);
    const wire = JSON.stringify(card);
    expect(wire).not.toContain("permissions.yaml");
    expect(wire).not.toContain("rule_source");
    expect(wire).not.toContain("suggested_rule_yaml");
    expect(wire).not.toContain("/etc/");
    expect(wire).toContain("bash *"); // the pattern and the note stay: they are the explanation
    expect(wire).toContain("sandbox");
  });

  it("refuses to render a permission prompt it cannot read", () => {
    for (const missing of ["tool", "kind", "mode", "reason"]) {
      const prompt = permissionRow().prompt as Record<string, unknown>;
      delete prompt[missing];
      const card = cardFor(makeInterrupt({ prompt }));
      expect(card.kind).toBe("unreadable");
    }
  });

  it("drops an unknown scope instead of rendering a button the server would refuse", () => {
    const card = cardFor(
      permissionRow({ scopes: ["once", "always", "session"] }),
    );
    expect(card.kind === "permission" && card.scopes).toEqual([
      "once",
      "session",
    ]);
  });

  it("falls back to `once` when scopes is empty or foreign", () => {
    // `once` is the one outcome §13-D6 guarantees exists, and the row is still readable.
    for (const scopes of [[], ["always"], null, "once"]) {
      const card = cardFor(permissionRow({ scopes }));
      expect(card.kind === "permission" && card.scopes).toEqual(["once"]);
    }
  });

  it("narrows a question prompt: options, multi-select, and the server-granted free text", () => {
    const card = cardFor(
      makeInterrupt({
        type: "question",
        prompt: {
          questions: [
            {
              question: "which environment?",
              header: "env",
              options: [
                { label: "staging", description: "the preview stack" },
                { label: "prod", description: null },
              ],
              multi_select: false,
              allow_other: true,
            },
          ],
        },
      }),
    );
    expect(card).toEqual({
      kind: "question",
      type: "question",
      questions: [
        {
          question: "which environment?",
          header: "env",
          options: [
            { label: "staging", description: "the preview stack" },
            { label: "prod", description: null },
          ],
          multiSelect: false,
          allowOther: true,
        },
      ],
    });
  });

  it("invalidates the whole question prompt when one question is unreadable", () => {
    // Answering the readable subset would be answering a question the model never asked.
    const card = cardFor(
      makeInterrupt({
        type: "question",
        prompt: {
          questions: [
            {
              question: "ok?",
              options: [{ label: "yes" }, { label: "no" }],
            },
            { options: [{ label: "orphan" }] },
          ],
        },
      }),
    );
    expect(card.kind).toBe("unreadable");
  });

  it("refuses a question prompt with no options to choose from", () => {
    const card = cardFor(
      makeInterrupt({
        type: "question",
        prompt: { questions: [{ question: "anything?", options: [] }] },
      }),
    );
    expect(card.kind).toBe("unreadable");
  });

  it("narrows a plan prompt and keeps the offered modes in the row's own order", () => {
    const card = cardFor(
      makeInterrupt({
        type: "plan_approval",
        toolCallId: null,
        prompt: {
          tool: "exit_plan_mode",
          from_mode: "plan",
          modes: ["default", "acceptEdits"],
          plan: "# plan\n1. read the tests\n2. fix the reducer",
          reason: "this plan would move the conversation out of plan mode",
        },
      }),
    );
    expect(card.kind === "plan" && card.modes).toEqual([
      "default",
      "acceptEdits",
    ]);
    expect(card.kind === "plan" && card.fromMode).toBe("plan");
  });

  it("refuses a plan prompt that offers nowhere to go", () => {
    // `modes[0]` is the default answer, so an empty set is not a card — it is a row this
    // build was not written against.
    const card = cardFor(
      makeInterrupt({
        type: "plan_approval",
        prompt: {
          tool: "exit_plan_mode",
          from_mode: "plan",
          modes: [],
          plan: "…",
          reason: "…",
        },
      }),
    );
    expect(card.kind).toBe("unreadable");
  });

  it("renders a form elicitation as an answerable card (T11.4)", () => {
    const card = cardFor(
      makeInterrupt({
        type: "elicitation",
        toolCallId: null,
        prompt: {
          server: "fs-demo",
          mode: "form",
          message: "choose a color",
          fields: [
            {
              name: "color",
              label: "Color",
              type: "enum",
              required: true,
              options: ["red", "green"],
              minimum: null,
              maximum: null,
            },
            {
              name: "note",
              label: "Note",
              type: "string",
              required: false,
              options: [],
              minimum: null,
              maximum: null,
            },
          ],
          url: null,
        },
      }),
    );
    expect(card.kind).toBe("elicitation");
    if (card.kind !== "elicitation") return;
    expect(card.server).toBe("fs-demo");
    expect(card.mode).toBe("form");
    expect(card.fields.map((f) => f.name)).toEqual(["color", "note"]);
    expect(card.fields[0].options).toEqual(["red", "green"]);
    // The card carries exactly the declared fields — nothing invented, nothing echoed.
    expect(JSON.stringify(card)).not.toContain("argv");
  });

  it("renders a URL elicitation and refuses non-http targets structurally server-side", () => {
    const card = cardFor(
      makeInterrupt({
        type: "elicitation",
        toolCallId: null,
        prompt: {
          server: "oauth-demo",
          mode: "url",
          message: "approve this connection",
          url: "https://example.test/approve",
          fields: [],
        },
      }),
    );
    expect(card.kind === "elicitation" && card.mode).toBe("url");
    expect(card.kind === "elicitation" && card.url).toBe(
      "https://example.test/approve",
    );
  });

  it("gives an unreadable elicitation a card with no buttons and names why", () => {
    // The kind is answerable now, but a row whose prompt does not parse still has to
    // say so rather than render a half-form: approving from a card you cannot read is
    // worse than waiting.
    for (const prompt of [
      { server: "s", mode: "form" }, // no message
      { server: "s", mode: "url", message: "m" }, // no url
      { server: "s", mode: "magic", message: "m", fields: [] }, // unknown mode
      {
        server: "s",
        mode: "form",
        message: "m",
        fields: [{ name: "x", type: "wat" }], // unknown field type
      },
    ]) {
      const card = cardFor(makeInterrupt({ type: "elicitation", prompt }));
      expect(card.kind).toBe("unreadable");
    }
  });

  it("treats a non-object prompt as unreadable rather than throwing", () => {
    // A hand-inserted row or an older shape can carry anything in `prompt_json`; the page
    // must still render (as a card with no buttons) instead of taking the tray down.
    for (const prompt of [null, "text", 7, ["a"], undefined]) {
      expect(cardFor({ ...makeInterrupt(), prompt } as never).kind).toBe(
        "unreadable",
      );
    }
  });
});

describe("building the /resolve body", () => {
  it("spells the scope once (§7's field), never twice", () => {
    // `hitl/permission.py::_validate_answer` refuses a request whose two spellings disagree,
    // so writing both would be a bug with a 400 as its only symptom.
    expect(permissionBody("once")).toEqual({
      response: { decision: "allow" },
      scope: "once",
    });
    expect(permissionBody("session")).toEqual({
      response: { decision: "allow" },
      scope: "session",
    });
  });

  it("sends no scope with a denial", () => {
    const body = permissionBody("deny");
    expect(body).toEqual({ response: { decision: "deny" } });
    expect("scope" in body).toBe(false);
    expect(body.response?.["scope"]).toBeUndefined();
  });

  it("omits empty selections and blank free text from a question answer", () => {
    const body = questionBody([
      { index: 0, selected: ["staging"], other: "   " },
      { index: 1, selected: [], other: "  nightly, after 03:00  " },
      { index: 2, selected: [], other: null },
    ]);
    expect(body).toEqual({
      response: {
        answers: [
          { index: 0, selected: ["staging"] },
          { index: 1, other: "nightly, after 03:00" },
          { index: 2 },
        ],
      },
    });
  });

  it("sends every question index on a skip (empty is the decline the server reads)", () => {
    // A *missing* index is a 400 ("questions […] were left out of the answer"); an empty one
    // is "(no answer)", which `render_answers` distinguishes from agreement.
    const body = questionBody([
      { index: 0, selected: [], other: null },
      { index: 1, selected: [], other: null },
    ]);
    expect(body.response?.["answers"]).toEqual([{ index: 0 }, { index: 1 }]);
  });

  it("elicitation: accept carries content, every other action carries none", () => {
    expect(elicitationBody("accept", { color: "green" })).toEqual({
      response: { action: "accept", content: { color: "green" } },
    });
    expect(elicitationBody("accept")).toEqual({
      response: { action: "accept" },
    });
    expect(elicitationBody("decline")).toEqual({
      response: { action: "decline" },
    });
    expect(elicitationBody("cancel")).toEqual({
      response: { action: "cancel" },
    });
  });

  it("omits the mode from a plan denial and includes it on an approval", () => {
    expect(planBody({ decision: "deny", mode: null })).toEqual({
      response: { decision: "deny" },
    });
    expect(planBody({ decision: "allow", mode: "default" })).toEqual({
      response: { decision: "allow", mode: "default" },
    });
    // An allow whose mode could not be resolved is the server's `modes[0]` case: send the
    // decision and let the row decide, rather than guessing the same default here.
    expect(planBody({ decision: "allow", mode: null })).toEqual({
      response: { decision: "allow" },
    });
  });
});

describe("the queue store", () => {
  it("starts as `not yet read`, which is not the same as empty", () => {
    const state = emptyQueue();
    expect(badge(state)).toEqual({ count: 0, truncated: false, known: false });
  });

  it("takes the page as the queue: only pending rows, and `truncated` as the server said it", () => {
    const state = mergePage(
      emptyQueue(),
      makeInterruptPage(
        [
          permissionRow(),
          makeInterrupt({ id: "int-gone", status: "resolved" }),
        ],
        true,
      ),
    );
    expect(Object.keys(state.pending)).toEqual(["int-1"]);
    expect(badge(state)).toEqual({ count: 1, truncated: true, known: true });
    expect(state.error).toBeNull();
  });

  it("replaces rather than unions: a row that left the page leaves the store", () => {
    let state = mergePage(emptyQueue(), makeInterruptPage([permissionRow()]));
    state = mergePage(state, makeInterruptPage([]));
    expect(state.pending).toEqual({});
    // …and its dismissal flag leaves with it, so ✕ cannot silence a future row.
    expect(state.hidden).toEqual({});
  });

  it("keeps an in-flight flag and a card error only while the row is still pending", () => {
    const row = permissionRow();
    let state = mergePage(emptyQueue(), makeInterruptPage([row]));
    state = beginResolve(state, row.id, "session");
    // The same row, re-read: the answer has not landed yet, so the button stays quiet.
    state = mergePage(state, makeInterruptPage([row]));
    expect(state.sending).toEqual({ [row.id]: "session" });

    state = mergePage(state, makeInterruptPage([]));
    expect(state.sending).toEqual({});
    expect(state.errors).toEqual({});
  });

  it("clears the previous card error when a new answer starts", () => {
    let state = mergePage(emptyQueue(), makeInterruptPage([permissionRow()]));
    state = resolveRejected(state, "int-1", "run-1", {
      status: 400,
      code: "invalid_request",
      message: "this approval has no expressible session scope",
    });
    expect(state.errors["int-1"]).toContain("expressible session scope");
    state = beginResolve(state, "int-1", "once");
    expect(state.errors).toEqual({});
    expect(state.sending["int-1"]).toBe("once");
  });

  it("reports a queue-wide read failure without emptying the tray", () => {
    let state = mergePage(emptyQueue(), makeInterruptPage([permissionRow()]));
    state = mergeFailure(state, "cannot reach the service");
    expect(state.error).toBe("cannot reach the service");
    expect(Object.keys(state.pending)).toEqual(["int-1"]);
  });

  it("drops the row and reports what an accepted answer did", () => {
    let state = mergePage(emptyQueue(), makeInterruptPage([permissionRow()]));
    state = beginResolve(state, "int-1", "once");
    state = resolveDelivered(
      state,
      "int-1",
      makeResolveResponse({ delivered: "waiter" }),
    );
    expect(state.pending).toEqual({});
    expect(state.sending).toEqual({});
    expect(state.outcomes).toEqual([
      {
        id: "int-1",
        runId: "run-1",
        sentence: "answered — the run is continuing",
      },
    ]);
  });

  it("treats a 409 as the queue moving, not as a card fault", () => {
    let state = mergePage(emptyQueue(), makeInterruptPage([permissionRow()]));
    state = resolveRejected(state, "int-1", "run-1", {
      status: 409,
      code: "conflict",
      message:
        "interrupt is already expired; the wait ended without this answer",
    });
    expect(state.pending).toEqual({});
    expect(state.errors).toEqual({});
    expect(state.outcomes[0]?.sentence).toContain("already ended");
  });

  it("treats a 404 the same way, with its own sentence", () => {
    let state = mergePage(emptyQueue(), makeInterruptPage([permissionRow()]));
    state = resolveRejected(state, "int-1", "run-1", {
      status: 404,
      code: "not_found",
      message: "interrupt not found",
    });
    expect(state.pending).toEqual({});
    expect(state.outcomes[0]?.sentence).toContain("that request is gone");
  });

  it("keeps the card when the answer itself was refused", () => {
    // A 400 is fixable by the user (the row never offered that scope, the label was made
    // up, …): the card stays with its buttons and carries the server's sentence.
    let state = mergePage(emptyQueue(), makeInterruptPage([permissionRow()]));
    state = resolveRejected(state, "int-1", "run-1", {
      status: 400,
      code: "invalid_request",
      message:
        "'nope' was not one of this plan's offered modes (default, acceptEdits)",
    });
    expect(Object.keys(state.pending)).toEqual(["int-1"]);
    expect(state.errors["int-1"]).toContain("offered modes");
    expect(state.outcomes).toEqual([]);
  });

  it("promotes an expired session to a panel-wide failure", () => {
    let state = mergePage(emptyQueue(), makeInterruptPage([permissionRow()]));
    state = resolveRejected(state, "int-1", "run-1", {
      status: 401,
      code: "unauthenticated",
      message: "session required",
    });
    expect(state.error).toContain("sign in again");
    // The card stays (nothing about it was wrong) and nothing is in flight.
    expect(Object.keys(state.pending)).toEqual(["int-1"]);
    expect(state.sending).toEqual({});
  });

  it("hides and restores a card without answering it", () => {
    let state = mergePage(emptyQueue(), makeInterruptPage([permissionRow()]));
    const runIds = new Set(["run-1"]);
    state = dismissCard(state, "int-1");
    expect(pendingFor(state, runIds)).toEqual([]);
    expect(hiddenCount(state, runIds)).toBe(1);
    expect(badge(state).count).toBe(1); // still waiting: ✕ is not an answer

    state = restoreCard(state, "int-1");
    expect(pendingFor(state, runIds).map((c) => c.interrupt.id)).toEqual([
      "int-1",
    ]);
    expect(hiddenCount(state, runIds)).toBe(0);
  });

  it("restores every hidden card at once, and does not touch the rows", () => {
    let state = mergePage(
      emptyQueue(),
      makeInterruptPage([
        makeInterrupt({ id: "a", ageMin: 1 }),
        makeInterrupt({ id: "b", ageMin: 2 }),
      ]),
    );
    state = restoreCards(dismissCard(dismissCard(state, "a"), "b"));
    expect(state.hidden).toEqual({});
    expect(Object.keys(state.pending)).toEqual(["a", "b"]);
  });

  it("drops a row whose deadline passed, with the sentence its kind deserves", () => {
    let state = mergePage(
      emptyQueue(),
      makeInterruptPage([
        makeInterrupt({ id: "p", type: "permission", ageMin: 1 }),
        makeInterrupt({ id: "q", type: "question", ageMin: 2 }),
        makeInterrupt({ id: "l", type: "plan_approval", ageMin: 3 }),
      ]),
    );
    state = expireOverdue(state, ["p", "q", "l"]);
    expect(state.pending).toEqual({});
    expect(state.outcomes.map((o) => o.sentence)).toEqual([
      expiredSentence("permission"),
      expiredSentence("question"),
      expiredSentence("plan_approval"),
    ]);
    // An unanswered question reaching the model as "(no answer)" is the fact worth telling.
    expect(state.outcomes[1]?.sentence).toContain("nobody answered");
  });

  it("ignores an expiry sweep for rows it no longer holds", () => {
    const state = emptyQueue();
    expect(expireOverdue(state, ["nope"])).toBe(state);
    expect(expireOverdue(state, [])).toBe(state);
  });

  it("remembers only the last few outcomes, and one per row", () => {
    let state = emptyQueue();
    for (const id of ["a", "b", "c", "d"]) {
      state = resolveDelivered(
        state,
        id,
        makeResolveResponse({
          interrupt: makeInterrupt({ id, status: "resolved" }),
        }),
      );
    }
    expect(state.outcomes.map((o) => o.id)).toEqual(["b", "c", "d"]);
    // Re-answering the same row (a replay after a 409 dance) replaces instead of stacking.
    state = resolveDelivered(
      state,
      "d",
      makeResolveResponse({ interrupt: makeInterrupt({ id: "d" }) }),
    );
    expect(state.outcomes.filter((o) => o.id === "d")).toHaveLength(1);
  });

  it("filters outcomes by run, and drops them on acknowledgement", () => {
    let state = resolveDelivered(
      emptyQueue(),
      "a",
      makeResolveResponse({
        interrupt: makeInterrupt({
          id: "a",
          runId: "run-x",
          status: "resolved",
        }),
      }),
    );
    expect(outcomesFor(state, new Set(["run-1"]))).toEqual([]);
    expect(outcomesFor(state, new Set(["run-x"]))).toHaveLength(1);
    state = clearOutcome(state, "a");
    expect(state.outcomes).toEqual([]);
  });
});

describe("reading the queue for one thread", () => {
  const row = permissionRow({}, { id: "here", runId: "run-a", ageMin: 2 });
  const older = makeInterrupt({ id: "first", runId: "run-a", ageMin: 1 });
  const elsewhere = makeInterrupt({ id: "there", runId: "run-z", ageMin: 3 });

  function seeded(): QueueState {
    return mergePage(emptyQueue(), makeInterruptPage([elsewhere, row, older]));
  }

  it("collects run ids from history, the live fold, and the active run", () => {
    const ids = knownRunIds(
      [
        makeTextMessage("user", "hi", { runId: "run-a" }),
        makeTextMessage("user", "?", { runId: null }),
      ],
      [makeRunUi({ runId: "run-b" })],
      "run-c",
    );
    expect([...ids].sort()).toEqual(["run-a", "run-b", "run-c"]);
  });

  it("shows only this thread's waits, oldest first", () => {
    const cards = pendingFor(seeded(), new Set(["run-a"]));
    expect(cards.map((c) => c.interrupt.id)).toEqual(["first", "here"]);
  });

  it("gives up on a row whose prompt cannot be read, and says so per card", () => {
    const state = mergePage(
      emptyQueue(),
      makeInterruptPage([
        makeInterrupt({
          id: "broken",
          type: "permission",
          prompt: { tool: "bash" },
        }),
      ]),
    );
    const [card] = pendingFor(state, new Set(["run-1"]));
    expect(card?.card.kind).toBe("unreadable");
  });

  it("counts the whole user-wide queue for the badge, not just this thread", () => {
    expect(badge(seeded()).count).toBe(3);
  });

  it("lists the runs a per-thread marker needs", () => {
    expect([...waitingRunIds(seeded())].sort()).toEqual(["run-a", "run-z"]);
  });

  it("sorts equal timestamps by id so the order is a function, not a coincidence", () => {
    const same = makeInterruptPage([
      makeInterrupt({ id: "b", ageMin: 5 }),
      makeInterrupt({ id: "a", ageMin: 5 }),
    ]);
    const rows = sortedPending(mergePage(emptyQueue(), same).pending);
    expect(rows.map((r) => r.id)).toEqual(["a", "b"]);
  });
});

describe("finding the whole call behind an approval", () => {
  function runWith(calls: ReturnType<typeof makeToolCallUi>[]) {
    return [makeRunUi({ bubbles: [makeBubbleUi({ toolCalls: calls })] })];
  }

  it("pairs a parked call with the one card of that name still open", () => {
    const runs = runWith([
      makeToolCallUi({ name: "read_file", status: "completed", args: "{}" }),
      makeToolCallUi({
        name: "bash",
        status: "streaming",
        args: '{"command":"git push origin main"}',
        callId: "call_9",
      }),
    ]);
    expect(parkedCall(runs, "bash")).toEqual({
      args: '{"command":"git push origin main"}',
      callId: "call_9",
    });
  });

  it("refuses to guess when two calls of that name are both open", () => {
    // Showing a different call's arguments under an "allow" button is the one mistake this
    // card must not make, so ambiguity returns nothing and the card falls back to `target`.
    const runs = runWith([
      makeToolCallUi({ name: "bash", status: "streaming" }),
      makeToolCallUi({ name: "bash", status: "streaming", callId: "call_b" }),
    ]);
    expect(parkedCall(runs, "bash")).toBeNull();
  });

  it("returns nothing once the call has a terminal frame (the wait is not that call's)", () => {
    const runs = runWith([
      makeToolCallUi({ name: "bash", status: "failed", code: "denied" }),
    ]);
    expect(parkedCall(runs, "bash")).toBeNull();
  });

  it("returns nothing when the args never streamed", () => {
    const runs = runWith([makeToolCallUi({ name: "bash", args: "  " })]);
    expect(parkedCall(runs, "bash")).toBeNull();
  });
});

describe("deadlines", () => {
  it("computes the remainder from the row and an injected clock", () => {
    const timeoutAt = new Date(NOW + 252_000).toISOString();
    expect(remainingMs(timeoutAt, NOW)).toBe(252_000);
    expect(isOverdue(timeoutAt, NOW)).toBe(false);
    expect(isOverdue(timeoutAt, NOW + 300_000)).toBe(true);
  });

  it("says a foreign timestamp as no countdown, never as an expired wait", () => {
    expect(remainingMs("not-a-date", NOW)).toBeNull();
    expect(isOverdue("not-a-date", NOW)).toBe(false);
    expect(deadlineLabel("not-a-date", NOW)).toBe("waiting for an answer");
  });

  it("words a countdown per magnitude", () => {
    expect(deadlineLabel(new Date(NOW + 9_000).toISOString(), NOW)).toBe(
      "expires in 9s",
    );
    expect(deadlineLabel(new Date(NOW + 252_000).toISOString(), NOW)).toBe(
      "expires in 4m 12s",
    );
    expect(deadlineLabel(new Date(NOW + 3_780_000).toISOString(), NOW)).toBe(
      "expires in 1h 03m",
    );
    expect(deadlineLabel(new Date(NOW - 1).toISOString(), NOW)).toBe("expired");
  });
});

describe("saying what an answer did", () => {
  it("separates a woken waiter from a rebuilt run", () => {
    expect(
      deliveredSentence(makeResolveResponse({ delivered: "waiter" })),
    ).toBe("answered — the run is continuing");
    expect(
      deliveredSentence(
        makeResolveResponse({ delivered: "resumed", resumed_calls: 2 }),
      ),
    ).toContain("2 parked calls resumed");
    expect(
      deliveredSentence(
        makeResolveResponse({ delivered: "resumed", resumed_calls: 1 }),
      ),
    ).toContain("1 parked call resumed");
    expect(
      deliveredSentence(
        makeResolveResponse({ delivered: "resumed", resumed_calls: 0 }),
      ),
    ).toBe("answered — the run was restarted");
  });

  it("explains `recorded` with the reason the endpoint reported", () => {
    expect(
      deliveredSentence(
        makeResolveResponse({
          delivered: "recorded",
          resume_reason: "thread_archived",
        }),
      ),
    ).toContain("thread is archived");
    expect(
      deliveredSentence(
        makeResolveResponse({
          delivered: "recorded",
          resume_reason: "model_changed",
        }),
      ),
    ).toContain("not resumed");
    // No reason means nothing needed continuing: saying "could not resume" would be a lie.
    expect(
      deliveredSentence(makeResolveResponse({ delivered: "recorded" })),
    ).toBe("answered — your decision is recorded");
  });

  it("reads a run status as the run status it is", () => {
    expect(resumeReasonSentence("cancelled")).toContain("already cancelled");
    expect(resumeReasonSentence("live")).toContain("already running here");
    expect(resumeReasonSentence("invented_reason")).toContain(
      "(invented_reason)",
    );
    expect(resumeReasonSentence(null)).toBeNull();
  });

  it("classifies a rejection into one sentence and one transition", () => {
    expect(
      classifyRejection({ status: 409, code: "conflict", message: "x" }),
    ).toEqual({
      message: "that wait had already ended",
      gone: true,
      session: null,
    });
    expect(
      classifyRejection({ status: 404, code: "not_found", message: "x" }).gone,
    ).toBe(true);
    expect(
      classifyRejection({
        status: 401,
        code: "unauthenticated",
        message: "session required",
      }).session,
    ).toContain("sign in again");
    expect(
      classifyRejection({
        status: 400,
        code: "invalid_request",
        message: "bad scope",
      }),
    ).toEqual({ message: "bad scope", gone: false, session: null });
    // An envelope with no message still gets a sentence, not an empty red strip.
    expect(
      classifyRejection({ status: 400, code: "invalid_request", message: "" })
        .message,
    ).toBe("the service refused this answer");
  });
});
