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
