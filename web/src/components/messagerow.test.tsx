import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";

import { MessageRow, fromBubble, fromHistory } from "@/components/MessageRow";
import type { MessageView } from "@/types/generated/api";
import type { BubbleUi, RunUi } from "@/lib/reduce";

/**
 * Layout contract for transcript rows (T5.5 UI pass): the row itself carries no
 * "you"/"assistant" label (the sidebar owns identity), user messages are a right-aligned
 * bubble capped below full column width, and the rare system/tool row keeps its label.
 * Asserted on static markup — alignment is a class, not a computed style, so the string
 * is the right place to pin it (no jsdom).
 */

function historyMessage(role: MessageView["role"], text: string): MessageView {
  return {
    id: `m-${role}`,
    seq: 1,
    role,
    run_id: null,
    client_msg_id: null,
    created_at: "2026-01-01T00:00:00+00:00",
    parts: [{ type: "text", payload: { text }, artifact_id: null }],
  };
}

function makeRun(partial: Partial<RunUi> = {}): RunUi {
  const bubble: BubbleUi = {
    key: "run-1:1",
    runId: "run-1",
    seq: 1,
    turn: 1,
    model: "gpt-x",
    text: "answer body",
    thinking: "",
    toolCalls: [],
    status: "completed",
    messageId: null,
    stopReason: null,
    abortedReason: null,
    implicit: false,
  };
  return {
    runId: "run-1",
    status: "completed",
    model: "gpt-x",
    lastSeq: 1,
    lastCursor: 1,
    gap: false,
    sawRunStarted: true,
    bubbles: [bubble],
    usage: null,
    terminal: null,
    error: null,
    notes: [],
    ignored: {},
    ...partial,
  };
}

describe("MessageRow", () => {
  it("renders a user message right-aligned and width-capped, with no 'you' label", () => {
    const html = renderToStaticMarkup(
      <MessageRow
        message={fromHistory(historyMessage("user", "my question"))}
      />,
    );
    expect(html).toContain("justify-end");
    expect(html).toContain("max-w-[66%]");
    expect(html).toContain("my question");
    // no role label at all
    expect(html).not.toMatch(/>\s*you\s*</i);
    expect(html).not.toMatch(/>\s*user\s*</i);
  });

  it("renders an assistant message full-width, markdown, with no 'assistant' label", () => {
    const html = renderToStaticMarkup(
      <MessageRow
        message={fromHistory(historyMessage("assistant", "# Head"))}
      />,
    );
    expect(html).not.toContain("justify-end");
    expect(html).toContain("<h1>Head</h1>");
    expect(html).not.toMatch(/>\s*assistant\s*</i);
  });

  it("keeps the role label on a system row (unchanged) and does not right-align it", () => {
    const html = renderToStaticMarkup(
      <MessageRow
        message={fromHistory(historyMessage("system", "a system note"))}
      />,
    );
    expect(html).toContain("system");
    expect(html).not.toContain("justify-end");
  });

  it("shows an assistant status note without a role label", () => {
    const run = makeRun({
      status: "failed",
      terminal: {
        type: "run.failed",
        status: "failed",
        turns: null,
        messages: null,
        totalTokens: null,
        errorCode: "provider_error",
        notes: [],
      },
    });
    const rendered = fromBubble(run, run.bubbles[0], true);
    expect(rendered.note).not.toBeNull();
    const html = renderToStaticMarkup(<MessageRow message={rendered} />);
    expect(html).toContain(rendered.note as string);
    expect(html).not.toMatch(/>\s*assistant\s*</i);
  });
});

/**
 * The tool card (T6.8). What the row has to show, and why each piece is asserted here
 * rather than in the reducer: the reducer owns the fold (see reduce.test.ts), and this
 * owns the *sentence a user reads* — a refusal that renders as "failed", or a truncated
 * result that renders as if it were complete, are both bugs the fold cannot see.
 */
describe("tool cards", () => {
  function bubbleWith(tool: BubbleUi["toolCalls"][number]): RunUi {
    const run = makeRun();
    return { ...run, bubbles: [{ ...run.bubbles[0], toolCalls: [tool] }] };
  }

  const base = {
    index: 0,
    callId: "call_a",
    name: "read_file",
    args: '{"path": "notes/a.txt"}',
    resultChars: null,
    code: null,
    preview: null,
    artifactId: null,
  };

  it("shows a completed call with its arguments and result, collapsed", () => {
    const run = bubbleWith({
      ...base,
      status: "completed",
      preview: "hello from the workspace",
      resultChars: 24,
    });
    const html = renderToStaticMarkup(
      <MessageRow message={fromBubble(run, run.bubbles[0], true)} />,
    );
    expect(html).toContain("read_file");
    expect(html).toContain("done");
    expect(html).toContain("hello from the workspace");
    // React escapes the quotes in the static markup; the argument text itself is
    // rendered verbatim as text, never parsed or re-serialized.
    expect(html).toContain("&quot;path&quot;: &quot;notes/a.txt&quot;");
    // Collapsed: a row of successful calls must not become a wall of output. `open`
    // absent (not `open="false"`) is what a browser needs to keep it shut.
    expect(html).not.toContain("<details open");
  });

  it("shows why a call did not run, with the code and the refusal open", () => {
    const run = bubbleWith({
      ...base,
      name: "bash",
      status: "failed",
      code: "sandbox_unavailable",
      preview: "this build has no sandbox wired",
      resultChars: 29,
    });
    const html = renderToStaticMarkup(
      <MessageRow message={fromBubble(run, run.bubbles[0], true)} />,
    );
    expect(html).toContain("bash");
    expect(html).toContain("failed");
    expect(html).toContain("sandbox_unavailable");
    expect(html).toContain("this build has no sandbox wired");
    expect(html).toContain("<details open");
  });

  it("says denied rather than failed when a rule stopped the call", () => {
    const run = bubbleWith({
      ...base,
      name: "write_file",
      status: "denied",
      code: "denied",
      preview: "tool write_file was not run",
      resultChars: 27,
    });
    const html = renderToStaticMarkup(
      <MessageRow message={fromBubble(run, run.bubbles[0], true)} />,
    );
    expect(html).toContain("denied");
    expect(html).not.toContain(">failed<");
  });

  it("says how much of a long result it is showing", () => {
    const run = bubbleWith({
      ...base,
      status: "completed",
      preview: "line 1",
      resultChars: 41902,
    });
    const html = renderToStaticMarkup(
      <MessageRow message={fromBubble(run, run.bubbles[0], true)} />,
    );
    // 6 of 41,902: without the total, a bounded preview reads as the whole answer.
    expect(html).toContain("6 of 41902 characters");
  });

  it("renders a persisted tool result the same way as a live one", () => {
    const message: MessageView = {
      id: "m-tool",
      seq: 2,
      role: "tool",
      run_id: "run-1",
      client_msg_id: null,
      created_at: "2026-01-01T00:00:00+00:00",
      parts: [
        {
          type: "tool_result",
          payload: {
            call_id: "call_a",
            name: "read_file",
            content: "hello from history",
            ok: true,
          },
          artifact_id: null,
        },
      ],
    };
    const html = renderToStaticMarkup(
      <MessageRow message={fromHistory(message)} />,
    );
    expect(html).toContain("hello from history");
    expect(html).toContain("read_file");
    // No bound line: history carries the whole result, so there is nothing to qualify.
    expect(html).not.toContain("characters");
  });
});
