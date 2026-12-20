import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";

import { MessageRow } from "@/components/MessageRow";
import { buildTranscript } from "@/lib/transcript";
import {
  makeBubbleUi,
  makeMessage,
  makePart,
  makeRunUi,
  makeTextMessage,
  makeToolCallUi,
} from "@/lib/testing";
import type { TranscriptItem } from "@/lib/transcript";
import type { MessageView } from "@/types/generated/api";

/**
 * The transcript's markup contract (T5.5's row shapes, T6.9's merged card).
 *
 * What the grouping rules *mean* on screen — the data itself is pinned in
 * `lib/transcript.test.ts`: a user row is a right-aligned bubble with no label, an assistant
 * turn-group is one card whose body is the final answer and whose collapsed `process` region
 * holds the thinking and one line per tool call, and a tool line says `tool: <name>` because
 * the persisted `role='tool'` row no longer gets a row of its own.
 *
 * Asserted on static markup — alignment and open/closed are classes and attributes, not
 * computed style, so the string is the right place to pin them (no jsdom).
 */

function render(item: TranscriptItem): string {
  return renderToStaticMarkup(<MessageRow item={item} />);
}

function historyItems(...messages: MessageView[]): TranscriptItem[] {
  return buildTranscript(messages, []);
}

function cardOf(messages: MessageView[]): TranscriptItem {
  const items = historyItems(...messages);
  expect(items).toHaveLength(1);
  return items[0];
}

/** One assistant row that called one tool and got one answer, as history stores it. */
function callAndAnswer(ok = true): MessageView[] {
  return [
    makeMessage({
      role: "assistant",
      runId: "run-1",
      id: "msg-a",
      parts: [
        makePart("thinking", { text: "let me look" }),
        makePart("tool_call", {
          id: "call_a",
          name: "read_file",
          arguments: '{"path": "notes/a.txt"}',
        }),
      ],
    }),
    makeMessage({
      role: "tool",
      runId: "run-1",
      id: "msg-t",
      parts: [
        makePart("tool_result", {
          call_id: "call_a",
          name: "read_file",
          content: ok ? "hello from the workspace" : "no such file",
          ok,
        }),
      ],
    }),
    makeMessage({
      role: "assistant",
      runId: "run-1",
      id: "msg-final",
      parts: [makePart("text", { text: "It says hello." })],
    }),
  ];
}

describe("plain rows", () => {
  it("renders a user message right-aligned and width-capped, with no 'you' label", () => {
    const html = render(cardOf([makeTextMessage("user", "my question")]));
    expect(html).toContain("justify-end");
    expect(html).toContain("max-w-[66%]");
    expect(html).toContain("my question");
    expect(html).not.toMatch(/>\s*you\s*</i);
    expect(html).not.toMatch(/>\s*user\s*</i);
    // The user's own text is never markdown: their `# comment` stays a comment.
    expect(html).not.toContain("<h1>");
  });

  it("shows a steering note's delivery sentence under the note (T8.6)", () => {
    // The row alone cannot say whether the agent read the interruption, and the composer
    // already told the reader it was accepted — so the sentence about *what happened to it*
    // belongs under it, sourced from the fold rather than from the row.
    const run = makeRunUi({ status: "running", terminal: null, steers: {} });
    const items = buildTranscript(
      [
        makeMessage({
          role: "user",
          runId: "run-1",
          parts: [makePart("text", { text: "use v2 instead", kind: "steer" })],
        }),
      ],
      [run],
    );
    const html = render(items[0]);
    expect(html).toContain("use v2 instead");
    expect(html).toContain("queued — read at the next turn");
    // Still the reader's own row: right-aligned, and its text is not promoted to markup.
    expect(html).toContain("justify-end");
    expect(html).not.toMatch(/<h1/i);
  });

  it("adds no sentence to an ordinary user row", () => {
    const html = render(cardOf([makeTextMessage("user", "plain words")]));
    expect(html).not.toContain("queued");
    expect(html).not.toContain("steering");
  });

  it("keeps the role label on a system row and does not right-align it", () => {
    const html = render(cardOf([makeTextMessage("system", "a system note")]));
    expect(html).toContain("system");
    expect(html).not.toContain("justify-end");
  });
});

describe("an answer with nothing behind it", () => {
  it("is one card of markdown and no process region at all", () => {
    const html = render(
      cardOf([
        makeMessage({
          role: "assistant",
          runId: "run-1",
          parts: [makePart("text", { text: "# Head" })],
        }),
      ]),
    );
    expect(html).toContain("<h1>Head</h1>");
    expect(html).not.toMatch(/>\s*assistant\s*</i);
    expect(html).not.toContain("process ·");
    expect(html).not.toContain("justify-end");
  });

  it("collapses thinking into its own block, as it always did", () => {
    const html = render(
      cardOf([
        makeMessage({
          role: "assistant",
          runId: "run-1",
          parts: [
            makePart("thinking", { text: "hmm" }),
            makePart("text", { text: "yes" }),
          ],
        }),
      ]),
    );
    expect(html).toContain("thinking");
    expect(html).toContain("hmm");
    expect(html).not.toContain("process ·");
  });
});

describe("one card per user input (T6.9)", () => {
  it("holds every turn of the run in a single card", () => {
    const items = historyItems(
      makeTextMessage("user", "read a.txt", { runId: "run-1" }),
      ...callAndAnswer(),
    );
    // The user's own bubble is its own item; everything the run produced is one card.
    expect(items).toHaveLength(2);
    const html = render(items[1]);
    expect(html).toContain("hello from the workspace");
    expect(html).toContain("It says hello.");
    expect(html).toContain("let me look");
    expect(html).not.toContain("TOOL");
  });

  it("names the process region by what it contains, and keeps the answer outside it", () => {
    const html = render(cardOf(callAndAnswer()));
    expect(html).toContain("process · 2 turns · 1 tool call");
    // One thinking block per turn, not one merged lump.
    expect(html).toContain("thinking · turn 1");
  });

  it("is open while the run is working so the tools are visible, not promised", () => {
    const run = makeRunUi({
      status: "running",
      terminal: null,
      bubbles: [
        makeBubbleUi({
          status: "open",
          text: "It says hello.",
          toolCalls: [
            makeToolCallUi({
              status: "streaming",
              preview: null,
              resultChars: null,
            }),
          ],
        }),
      ],
    });
    const html = render(buildTranscript([], [run])[0]);
    expect(html).toContain("running");
    expect(html).toContain("<details open");
  });

  it("closes the process region once the run is over and everything worked", () => {
    const html = render(cardOf(callAndAnswer(true)));
    // Done and clean: the collapsed line still names the work, the answer is what shows.
    expect(html).not.toContain("<details open");
  });

  it("leaves the process region open when a call went wrong", () => {
    const html = render(cardOf(callAndAnswer(false)));
    expect(html).toContain("<details open");
    expect(html).toContain("no such file");
  });
});

describe("tool cards", () => {
  function liveTool(tool: Partial<ReturnType<typeof makeToolCallUi>>) {
    const run = makeRunUi({
      status: "running",
      terminal: null,
      bubbles: [makeBubbleUi({ toolCalls: [makeToolCallUi(tool)] })],
    });
    return render(buildTranscript([], [run])[0]);
  }

  it("shows one line per call, from the role prefix through the result", () => {
    const html = render(cardOf(callAndAnswer()));
    // `tool: read_file  done` — the role word rides in front of the name so a single line
    // carries what ran and how it ended.
    expect(html).toContain("tool:");
    expect(html).toContain("read_file");
    expect(html).toContain("done");
    // React escapes the quotes; the argument text is rendered verbatim, never parsed.
    expect(html).toContain("&quot;path&quot;: &quot;notes/a.txt&quot;");
    expect(html).toContain("hello from the workspace");
  });

  it("shows arguments and result in the same card, collapsed when it worked", () => {
    const html = liveTool({
      status: "completed",
      preview: "hello from the workspace",
      resultChars: 24,
    });
    expect(html).toContain("arguments");
    expect(html).toContain("result");
    expect(html).toContain("hello from the workspace");
    expect(html).not.toContain("<details open");
  });

  it("shows why a call did not run, with the code and the refusal open", () => {
    const html = liveTool({
      name: "bash",
      status: "failed",
      code: "sandbox_unavailable",
      preview: "this build has no sandbox wired",
      resultChars: 29,
    });
    expect(html).toContain("bash");
    expect(html).toContain("failed");
    expect(html).toContain("sandbox_unavailable");
    expect(html).toContain("this build has no sandbox wired");
    expect(html).toContain("<details open");
  });

  it("says denied rather than failed when a rule stopped the call", () => {
    const html = liveTool({
      name: "write_file",
      status: "denied",
      code: "denied",
      preview: "tool write_file was not run",
      resultChars: 27,
    });
    expect(html).toContain("denied");
    expect(html).not.toContain(">failed<");
  });

  it("says how much of a long result it is showing", () => {
    const html = liveTool({
      status: "completed",
      preview: "line 1",
      resultChars: 41902,
    });
    // 6 of 41,902: without the total, a bounded preview reads as the whole answer.
    expect(html).toContain("6 of 41902 characters");
  });

  it("renders a persisted tool result the same way as a live one", () => {
    // The equivalence that matters: two producers, one card, one sentence.
    const history = render(cardOf(callAndAnswer()));
    const run = makeRunUi({
      status: "running",
      terminal: null,
      bubbles: [
        makeBubbleUi({
          thinking: "let me look",
          toolCalls: [
            makeToolCallUi({
              preview: "hello from the workspace",
              resultChars: 24,
            }),
          ],
        }),
        makeBubbleUi({ text: "It says hello." }),
      ],
    });
    const live = render(buildTranscript([], [run])[0]);
    for (const fragment of [
      "tool:",
      "read_file",
      "done",
      "hello from the workspace",
      "It says hello.",
      "process · 2 turns · 1 tool call",
    ]) {
      expect(history).toContain(fragment);
      expect(live).toContain(fragment);
    }
    // No bound line either side: the stream's preview length equals the whole result here.
    expect(history).not.toContain("characters");
    expect(live).not.toContain("characters");
  });
});

// —— T10.4a: the subagent block, one level inside the task card ————————————————
describe("subagent blocks inside task cards", () => {
  const childRunId = "01a27047-d951-7308-b01f-d9a21474e231";
  const messages = (): MessageView[] => [
    makeMessage({
      role: "assistant",
      runId: "run-1",
      parts: [
        makePart("tool_call", {
          id: "call-task",
          name: "task",
          arguments: '{"agent":"worker"}',
        }),
      ],
    }),
    makeMessage({
      role: "assistant",
      runId: childRunId,
      parts: [makePart("text", { text: "counted 12 functions" })],
    }),
    makeMessage({
      role: "tool",
      runId: "run-1",
      parts: [
        makePart("tool_result", {
          call_id: "call-task",
          name: "task",
          content: `# subagent worker (turns=3, tokens=1200, run=${childRunId}) — completed.\n\n12 test functions`,
          ok: true,
        }),
      ],
    }),
  ];

  it("renders the nested block with agent, state, and turn/tool counts", () => {
    const html = render(buildTranscript(messages(), [])[0]);
    expect(html).toContain("subagent · worker");
    expect(html).toContain("done");
    expect(html).toContain("3 turns");
    // The child's own dialogue is inside the card, one indent deeper.
    expect(html).toContain("counted 12 functions");
  });

  it("a completed subagent's block is shut; a running one is open", () => {
    const done = render(buildTranscript(messages(), [])[0]);
    // The *outer* tool card is completed too, so no `<details open` anywhere here.
    expect(done).not.toContain("<details open");

    const parent = makeRunUi({
      runId: "run-1",
      bubbles: [],
      delegations: {
        [childRunId]: {
          runId: childRunId,
          agent: "worker",
          callId: "call-task",
          depth: 1,
          status: "running",
          code: null,
        },
      },
    });
    const child = makeRunUi({
      runId: childRunId,
      parentRunId: "run-1",
      status: "running",
      terminal: null,
      bubbles: [
        makeBubbleUi({
          runId: childRunId,
          key: `${childRunId}:1`,
          text: "grep-ing now",
          status: "open",
        }),
      ],
    });
    // Mid-run view: only the call row exists; the fold carries the child.
    const running = render(
      buildTranscript([messages()[0]], [parent], [parent, child])[0],
    );
    expect(running).toContain("running");
    expect(running).toContain("grep-ing now");
    expect(running).toContain("<details open");
  });

  it("a failed subagent's block stays open with its state word", () => {
    const failed = [
      messages()[0],
      makeMessage({
        role: "tool",
        runId: "run-1",
        parts: [
          makePart("tool_result", {
            call_id: "call-task",
            name: "task",
            content: `# subagent worker (turns=8, run=${childRunId}) — timed out after its own limit, so it produced no final answer.`,
            ok: false,
          }),
        ],
      }),
    ];
    const html = render(buildTranscript(failed, [])[0]);
    expect(html).toContain("timed out");
    expect(html).toContain("<details open");
  });
});

// —— attachments on a user row (T14.8) ————————————————————————————————————————

describe("attachment chips and thumbnails (T14.8)", () => {
  function attachmentRow(): TranscriptItem {
    const items = historyItems(
      makeMessage({
        role: "user",
        parts: [
          makePart("text", { text: "look" }),
          makePart("image", {
            attachment_id: "a-1",
            name: "pic.png",
            media_type: "image/png",
            size: 2048,
            workdir_path: "attachments/t/a-1/pic.png",
          }),
          makePart("file", {
            attachment_id: "a-2",
            name: "data.csv",
            media_type: "text/csv",
            size: 512,
            workdir_path: "attachments/t/a-2/data.csv",
          }),
        ],
      }),
    );
    expect(items).toHaveLength(1);
    return items[0];
  }

  it("renders an image thumbnail against the thread-scoped bytes endpoint", () => {
    const html = renderToStaticMarkup(
      <MessageRow item={attachmentRow()} threadId="t-1" />,
    );
    // the img points at §7's read twin — same-origin, cookie-authed
    expect(html).toContain('<img src="/api/v1/threads/t-1/attachments/a-1"');
    expect(html).toContain('alt="pic.png"');
    // the file rides as a chip with its stored size
    expect(html).toContain("data.csv · 512 B");
    expect(html).toContain("look");
  });

  it("degrades images to name chips without a thread id", () => {
    const html = renderToStaticMarkup(
      <MessageRow item={attachmentRow()} threadId={null} />,
    );
    expect(html).not.toContain("<img");
    expect(html).toContain("pic.png · 2 KB");
    expect(html).toContain("data.csv · 512 B");
  });
});

// —— the centered timestamp above a user bubble ————————————————

describe("user row timestamp line", () => {
  const SUFFIX = "\n[Current time: 2026-12-20 14:32 (UTC+08:00) Sunday]";
  const NOW = Date.UTC(2026, 11, 20, 12, 0);

  function userRowHtml(text: string): string {
    const items = buildTranscript([makeTextMessage("user", text)], [], [], NOW);
    return render(items[0]);
  }

  it("shows the time centered above the bubble and never inside it", () => {
    const html = userRowHtml("what time is it" + SUFFIX);
    expect(html).toContain("today 14:32");
    expect(html).not.toContain("Current time");
    expect(html).not.toContain("Sunday");
    const timeAt = html.indexOf("today 14:32");
    const bubbleAt = html.indexOf("what time is it");
    expect(timeAt).toBeGreaterThan(-1);
    expect(timeAt).toBeLessThan(bubbleAt);
    // Centered against the whole message column: the time element sits in the
    // opening wrapper (a flex-col), before any `justify-end` bubble row — so
    // `text-center` appears in the markup leading up to it.
    const head = html.slice(0, timeAt);
    expect(head).toContain("text-center");
    expect(head).not.toContain("justify-end");
  });

  it("draws no time line when the transcript suppressed it", () => {
    // A pre-suffix row whose created_at is unparseable is the honest "no stamp"
    // case: the bubble renders exactly as before, with no orphan line.
    const items = buildTranscript(
      [makeTextMessage("user", "plain words", { createdAt: "not a date" })],
      [],
      [],
      NOW,
    );
    const html = render(items[0]);
    expect(html).not.toContain("text-center");
    expect(html).toContain("justify-end");
  });
});
