/**
 * Render assertions for the approval tray (docs/plan.md §9 T8.5).
 *
 * `renderToStaticMarkup`, not a DOM shim — the same stance as `capabilities.test.tsx`: the
 * contract is *what appears in the markup*, and static rendering returns exactly that string.
 * Click-driven behaviour (which button goes quiet, what a selection does to the body) is
 * pinned in `lib/interrupts.test.ts` and `lib/useInterrupts`'s pure transitions instead.
 *
 * The §13-D6 assertions are the load-bearing ones. They are written as "this string must not
 * appear anywhere in the card" over an adversarial row — a fixture that *does* carry a file
 * name, a line, an index and a paste-able YAML fragment — because the guarantee is about what
 * a user can see, and a field-by-field `toEqual` on the narrowed card would pass even if the
 * renderer grew a `{...prompt}` tomorrow.
 */

import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";

import { ApprovalCard, ApprovalTray } from "@/components/ApprovalCard";
import { cardFor, type PendingCard } from "@/lib/interrupts";
import {
  makeBubbleUi,
  makeInterrupt,
  makeRunUi,
  makeToolCallUi,
  resetClocks,
} from "@/lib/testing";
import type { RunUi } from "@/lib/reduce";
import type { Interrupt } from "@/types/generated/api";
import { beforeEach } from "vitest";

/** A row that leaks, if the renderer ever decides to show "whatever came back". */
const LEAKY_PROMPT = {
  tool: "bash",
  kind: "exec",
  target: "git push origin main",
  mode: "default",
  reason:
    "a configuration rule requires approval (pattern 'bash *'; note: shell runs in the sandbox)",
  grant_pattern: "bash *",
  scopes: ["once", "session"],
  rule_source: "config/permissions.yaml:14#3",
  suggested_rule_yaml: "- effect: allow\n  pattern: bash *",
};

function card(interrupt: Interrupt): PendingCard {
  return { interrupt, card: cardFor(interrupt) };
}

const NOOP = (): void => {};

function renderPermissionCard(
  interrupt: Interrupt = makeInterrupt({ prompt: LEAKY_PROMPT }),
  over: Partial<Parameters<typeof ApprovalCard>[0]> = {},
): string {
  return renderToStaticMarkup(
    <ApprovalCard
      card={card(interrupt)}
      sending={{}}
      errors={{}}
      now={Date.parse("1970-01-01T00:30:00.000Z")}
      runs={[]}
      endedRuns={new Set()}
      onAnswer={NOOP}
      onDismiss={NOOP}
      {...over}
    />,
  );
}

beforeEach(() => {
  resetClocks();
});

describe("the elicitation card (T11.4)", () => {
  const FORM_PROMPT = {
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
  };

  function renderElicitation(prompt: Record<string, unknown>): string {
    return renderToStaticMarkup(
      <ApprovalCard
        card={card(makeInterrupt({ type: "elicitation", prompt }))}
        sending={{}}
        errors={{}}
        now={Date.parse("1970-01-01T00:30:00.000Z")}
        runs={[]}
        endedRuns={new Set()}
        onAnswer={NOOP}
        onDismiss={NOOP}
      />,
    );
  }

  it("renders the server's message, its fields, and the server by name", () => {
    const html = renderElicitation(FORM_PROMPT);
    expect(html).toContain("choose a color");
    expect(html).toContain("fs-demo");
    expect(html).toContain("Color");
    expect(html).toContain("<option");
    expect(html).toContain("red");
  });

  it("starts with submit off while a required field is empty", () => {
    const html = renderElicitation(FORM_PROMPT);
    expect(html).toContain("disabled"); // the submit action, untouched form
    expect(html).toContain("decline"); // and declining stays honest
  });

  it("renders URL mode as a consent link, never inline markup of the server's text", () => {
    const html = renderElicitation({
      server: "oauth",
      mode: "url",
      message: "approve <b>this</b>",
      url: "https://example.test/approve",
      fields: [],
    });
    expect(html).toContain('href="https://example.test/approve"');
    expect(html).toContain("noreferrer");
    // the message is React-rendered text: the tag survives as text, not as markup
    expect(html).not.toContain("<b>this</b>");
    expect(html).toContain("approve &lt;b&gt;this&lt;/b&gt;");
  });

  it("an unreadable elicitation still shows a button-less explanation", () => {
    const html = renderElicitation({ server: "s", mode: "form" });
    expect(html).toContain("not in a shape this build can read");
    expect(html).not.toContain("decline");
  });
});

describe("the permission card", () => {
  it("shows what was asked: tool, principal, the engine's sentence, the three outcomes", () => {
    const html = renderPermissionCard();
    expect(html).toContain("bash");
    expect(html).toContain("git push origin main");
    expect(html).toContain("a configuration rule requires approval");
    expect(html).toContain("allow once");
    expect(html).toContain("allow for this session");
    expect(html).toContain("deny");
  });

  it("spells the remembered pattern next to the session button", () => {
    // "this session will remember `bash(git *)`" is the sentence that makes the button a
    // decision rather than a click.
    const html = renderPermissionCard();
    expect(html).toContain("remembers");
    expect(html).toContain("bash *");
    expect(html).toContain("until the service restarts");
  });

  it("never shows configuration identity, and never offers a copy affordance (§13-D6)", () => {
    const html = renderPermissionCard();
    for (const forbidden of [
      "permissions.yaml",
      "config/",
      ":14",
      "effect: allow",
      "rule_source",
      "suggested_rule_yaml",
      "kill -HUP",
      "SIGHUP",
      "copy",
      "always",
    ]) {
      expect(html, forbidden).not.toContain(forbidden);
    }
  });

  it("hides the session button when the row has no expressible scope", () => {
    // `/resolve` answers "this approval has no expressible session scope" for that case, so
    // rendering the button would be rendering a guaranteed 400.
    const html = renderPermissionCard(
      makeInterrupt({
        prompt: {
          ...LEAKY_PROMPT,
          target: null,
          grant_pattern: null,
          scopes: ["once"],
        },
      }),
    );
    expect(html).not.toContain("allow for this session");
    expect(html).toContain("without naming a target");
    expect(html).toContain("allow once");
  });

  it("goes quiet on the choice in flight, and only on its own label", () => {
    const html = renderPermissionCard(makeInterrupt({ prompt: LEAKY_PROMPT }), {
      sending: { "int-1": "session" },
    });
    expect(html).toContain("…");
    expect(html).toContain("disabled");
    expect(html).toContain("deny"); // the other buttons stay legible
  });

  it("shows the per-card refusal the store kept", () => {
    const html = renderPermissionCard(makeInterrupt({ prompt: LEAKY_PROMPT }), {
      errors: { "int-1": "this approval has no expressible session scope" },
    });
    expect(html).toContain("this approval has no expressible session scope");
    expect(html).toContain('role="alert"');
  });

  it("says when the run it belongs to has already ended", () => {
    const row = makeInterrupt({ prompt: LEAKY_PROMPT, runId: "run-dead" });
    const html = renderPermissionCard(row, {
      endedRuns: new Set(["run-dead"]),
    });
    expect(html).toContain("this run has already ended");
  });

  it("expands the whole call only when the pairing is exact", () => {
    const runs: RunUi[] = [
      makeRunUi({
        bubbles: [
          makeBubbleUi({
            toolCalls: [
              makeToolCallUi({
                name: "bash",
                status: "streaming",
                args: '{"command":"git push origin main"}',
              }),
            ],
          }),
        ],
      }),
    ];
    const html = renderPermissionCard(makeInterrupt({ prompt: LEAKY_PROMPT }), {
      runs,
    });
    expect(html).toContain("the whole call, as the model wrote it");
    // Escaped as text, of course — the assertion is on what the browser will show.
    expect(html).toContain(
      "{&quot;command&quot;:&quot;git push origin main&quot;}",
    );

    const ambiguous: RunUi[] = [
      makeRunUi({
        bubbles: [
          makeBubbleUi({
            toolCalls: [
              makeToolCallUi({ name: "bash", status: "streaming" }),
              makeToolCallUi({ name: "bash", status: "streaming" }),
            ],
          }),
        ],
      }),
    ];
    const quiet = renderPermissionCard(
      makeInterrupt({ prompt: LEAKY_PROMPT }),
      {
        runs: ambiguous,
      },
    );
    // Two parked calls of the same name: printing one of their arguments under an "allow"
    // button would be an accusation attached to the wrong call.
    expect(quiet).not.toContain("the whole call, as the model wrote it");
  });

  it("counts down to the row's own deadline", () => {
    const row = makeInterrupt({
      prompt: LEAKY_PROMPT,
      ageMin: 25,
      timeoutMin: 29,
    });
    const html = renderPermissionCard(row, {
      // Read at the 25-minute mark: the row's deadline is the 29th, so four minutes are left.
      now: Date.parse("1970-01-01T00:25:00.000Z"),
    });
    expect(html).toContain("expires in 4m 00s");
  });
});

describe("the question card", () => {
  function questionHtml(questions: unknown[]): string {
    return renderToStaticMarkup(
      <ApprovalCard
        card={card(makeInterrupt({ type: "question", prompt: { questions } }))}
        sending={{}}
        errors={{}}
        now={0}
        runs={[]}
        endedRuns={new Set()}
        onAnswer={NOOP}
        onDismiss={NOOP}
      />,
    );
  }

  it("renders one control per option, and the free-text field only when offered", () => {
    const html = questionHtml([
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
      {
        question: "how long?",
        header: null,
        options: [{ label: "1m" }, { label: "5m" }],
        multi_select: true,
        allow_other: false,
      },
    ]);
    expect(html).toContain("which environment?");
    expect(html).toContain("staging");
    expect(html).toContain("the preview stack");
    expect(html).toContain('type="radio"');
    expect(html).toContain('type="checkbox"');
    expect(html).toContain("pick any that apply");
    expect(html).toContain("or write your own answer");
    expect(html).toContain("env"); // the header chip
    expect(html).toContain("send answers");
    expect(html).toContain("no answer");
  });

  it("says that skipping is not agreeing", () => {
    // `render_answers` writes `(no answer)`, and silence reaching the model as consent is the
    // failure this line exists to prevent.
    expect(
      questionHtml([
        { question: "q", options: [{ label: "a" }, { label: "b" }] },
      ]),
    ).toContain("not the same as agreeing");
  });
});

describe("the plan approval card", () => {
  function planHtml(modes: string[]): string {
    return renderToStaticMarkup(
      <ApprovalCard
        card={card(
          makeInterrupt({
            type: "plan_approval",
            toolCallId: null,
            prompt: {
              tool: "exit_plan_mode",
              from_mode: "plan",
              modes,
              plan: "# plan\n\n1. read the reducer\n2. fix the fold",
              reason:
                "this plan would move the conversation out of plan mode; the user chooses what replaces it",
            },
          }),
        )}
        sending={{}}
        errors={{}}
        now={0}
        runs={[]}
        endedRuns={new Set()}
        onAnswer={NOOP}
        onDismiss={NOOP}
      />,
    );
  }

  it("renders the plan, one radio per offered mode, and the switch it would make", () => {
    const html = planHtml(["default", "acceptEdits"]);
    expect(html).toContain("read the reducer");
    expect(html).toContain("switch to");
    expect(html).toContain("approve → default");
    expect(html).toContain('value="acceptEdits"');
    expect(html).toContain("stay as we are");
  });

  it("offers only the modes this row offered", () => {
    // A deployment whose snapshot allows `default` alone must not show a second destination,
    // and an answer naming anything else is a 400 server-side.
    const html = planHtml(["default"]);
    expect(html).not.toContain('value="acceptEdits"');
  });

  it("states that the switch is session-scoped, not a configuration change", () => {
    expect(planHtml(["default"])).toContain("in this service process only");
  });

  it("carries no configuration identity either", () => {
    const html = planHtml(["default"]);
    for (const forbidden of [
      "permissions.yaml",
      "config/",
      "kill -HUP",
      "copy",
    ]) {
      expect(html, forbidden).not.toContain(forbidden);
    }
  });
});

describe("a card this build cannot answer", () => {
  it("says why, and shows no buttons", () => {
    // A kind this build has no handler for. The DDL closes the type set today, so the
    // case is future-facing by construction (a row from a newer server): the card must
    // still say the wait exists, name why there are no buttons, and offer only dismiss.
    const html = renderToStaticMarkup(
      <ApprovalCard
        card={card(
          // `type` the union does not know: cardFor must fall to its default branch
          // (UNSUPPORTED sentence), which is what a newer server's kind would hit.
          makeInterrupt({
            type: "some_future_kind" as never,
            toolCallId: null,
            prompt: { any: 1 },
          }),
        )}
        sending={{}}
        errors={{}}
        now={0}
        runs={[]}
        endedRuns={new Set()}
        onAnswer={NOOP}
        onDismiss={NOOP}
      />,
    );
    expect(html).toContain("cannot be answered from the chat yet");
    // No answer buttons at all — and the one control that is there is the dismiss, which
    // answers nothing and leaves the row pending.
    expect(html).not.toContain("allow");
    expect(html).not.toContain("deny");
    expect(html).toContain("hide this card");
  });

  it("still lets the user hide it", () => {
    const html = renderToStaticMarkup(
      <ApprovalCard
        card={card(makeInterrupt({ type: "question", prompt: { junk: 1 } }))}
        sending={{}}
        errors={{}}
        now={0}
        runs={[]}
        endedRuns={new Set()}
        onAnswer={NOOP}
        onDismiss={NOOP}
      />,
    );
    expect(html).toContain("hide this card");
  });
});

describe("the tray", () => {
  const permission = makeInterrupt({ id: "int-a", prompt: LEAKY_PROMPT });

  function renderTray(over: Partial<Parameters<typeof ApprovalTray>[0]> = {}) {
    return renderToStaticMarkup(
      <ApprovalTray
        cards={[card(permission)]}
        sending={{}}
        errors={{}}
        now={0}
        runs={[]}
        endedRuns={new Set()}
        onAnswer={NOOP}
        onDismiss={NOOP}
        hiddenCount={0}
        onRestoreAll={NOOP}
        outcomes={[]}
        onAcknowledge={NOOP}
        queueError={null}
        onRetry={NOOP}
        {...over}
      />,
    );
  }

  it("renders nothing when the thread holds no wait and no notice", () => {
    expect(renderTray({ cards: [] })).toBe("");
  });

  it("announces itself as the region that is waiting", () => {
    const html = renderTray();
    expect(html).toContain('aria-label="waiting for you"');
    expect(html).toContain('aria-live="polite"');
    // Non-modal on purpose (see the header): nothing here traps focus, so it is a group.
    expect(html).not.toContain('role="dialog"');
    expect(html).toContain('role="group"');
  });

  it("keeps the notices visible after the card is gone", () => {
    // The row leaves the queue the moment it is answered; the `delivered` sentence is the
    // part that has to survive it.
    const html = renderTray({
      cards: [],
      outcomes: [
        {
          id: "int-a",
          runId: "run-1",
          sentence:
            "answered — the run was restarted and 3 parked calls resumed",
        },
      ],
    });
    expect(html).toContain("the run was restarted");
  });

  it("offers the way back from ✕, and counts what is hidden", () => {
    const html = renderTray({ cards: [], hiddenCount: 2 });
    expect(html).toContain("2 waiting requests hidden");
  });

  it("says a stale queue is stale instead of showing an empty one", () => {
    const html = renderTray({
      cards: [],
      queueError: "cannot reach the service",
    });
    expect(html).toContain("may be out of date");
    expect(html).toContain("cannot reach the service");
    expect(html).toContain("retry");
  });
});
