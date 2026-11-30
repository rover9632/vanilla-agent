import { Markdown } from "@/components/Markdown";
import type { BubbleUi, RunUi } from "@/lib/reduce";
import type { MessagePartView, MessageView } from "@/types/generated/api";

/**
 * The one row shape the transcript renders, and the two normalizers that produce it.
 *
 * Why a common shape instead of two components: a message arrives either as a persisted
 * history row (`MessageView`, from `GET /threads/{id}/messages`) or as a live bubble (from
 * the event fold). They describe the same fact with different vocabulary — the row has
 * `parts`, the bubble has accumulated strings — and rendering them with two code paths is
 * how a frontend ends up showing the same answer two ways depending on whether the user was
 * watching when it was written. Normalizing here makes the *stream* the interesting case and
 * history the boring one, which is the direction the design wants.
 *
 * Assistant text renders through `Markdown` (T5.5), user text does not: the model is the
 * markdown author of this conversation, and echoing a user's paste back through a parser
 * can promote their `# comment` line to a heading. There is still no
 * `dangerouslySetInnerHTML` in this file, and now no route to it — `react-markdown` drops
 * raw HTML unless `rehype-raw` is added, which it deliberately is not.
 */

export interface RenderedTool {
  label: string;
  state: "streaming" | "completed" | "failed";
  detail: string | null;
}

export interface RenderedMessage {
  key: string;
  role: "user" | "assistant" | "tool" | "system";
  text: string;
  thinking: string;
  tools: RenderedTool[];
  /** A state word the row needs on screen: "interrupted", "failed: provider_error". */
  note: string | null;
  streaming: boolean;
}

export function fromHistory(message: MessageView): RenderedMessage {
  const text: string[] = [];
  const thinking: string[] = [];
  const tools: RenderedTool[] = [];
  for (const part of message.parts) {
    appendPart(part, text, thinking, tools);
  }
  return {
    key: message.id,
    role: message.role,
    text: text.join(""),
    thinking: thinking.join("\n"),
    tools,
    note: null,
    streaming: false,
  };
}

function appendPart(
  part: MessagePartView,
  text: string[],
  thinking: string[],
  tools: RenderedTool[],
): void {
  // `payload` is `Record<string, unknown>` at the wire level (T5.3 left it open because the
  // producers emit plain dicts), so every read here narrows rather than asserts. The keys
  // are the ones `app/agent/loop.py` writes: `{text}` for text/thinking, `{id, name,
  // arguments}` for a call, `{call_id, name, content, ok}` for a result.
  const payload = part.payload;
  const field = (key: string): string | null =>
    typeof payload[key] === "string" ? (payload[key] as string) : null;

  switch (part.type) {
    case "text": {
      const value = field("text");
      if (value !== null) text.push(value);
      return;
    }
    case "thinking": {
      const value = field("text");
      if (value !== null) thinking.push(value);
      return;
    }
    case "tool_call": {
      tools.push({
        label: field("name") ?? "tool",
        state: "completed",
        detail: field("arguments"),
      });
      return;
    }
    case "tool_result": {
      const ok = payload["ok"];
      tools.push({
        label: field("name") ?? "tool result",
        state: ok === false ? "failed" : "completed",
        detail: field("content"),
      });
      return;
    }
    default:
      // image / file: attachments are rejected before M6 (§7's 422), so a row carrying one
      // is from a future milestone. Ignoring it is better than rendering `undefined`.
      return;
  }
}

export function fromBubble(
  run: RunUi,
  bubble: BubbleUi,
  isLast: boolean,
): RenderedMessage {
  const streaming = bubble.status === "open";
  return {
    key: bubble.key,
    role: "assistant",
    text: bubble.text,
    thinking: bubble.thinking,
    tools: bubble.toolCalls.map((call) => ({
      label: call.name ?? "tool",
      state: call.status,
      detail: call.args === "" ? null : call.args,
    })),
    note: noteFor(run, bubble, isLast),
    streaming,
  };
}

/**
 * The note is the reducer's judgement, not a string invented here.
 *
 * `abortedReason` is either a §4 error code (`provider_error`, `max_turns_exceeded`, …) or
 * the run's terminal status, and an `implicit` bubble is one whose `message.started` frame
 * was above our resume cursor — a partial view, worth saying so.
 *
 * The run-level outcome ("cancelled", "failed: provider_error") is annotated on the **last**
 * bubble only: a multi-turn run that stopped mid-way has three complete answers and one
 * outcome, and repeating the outcome under each reads like three failures.
 */
function noteFor(run: RunUi, bubble: BubbleUi, isLast: boolean): string | null {
  if (bubble.status === "aborted") {
    const reason =
      bubble.abortedReason ?? run.terminal?.errorCode ?? run.status;
    return `interrupted (${reason})`;
  }
  if (bubble.implicit) return "partial view since reload";
  if (!isLast || run.terminal === null || run.status === "completed")
    return null;
  const code = run.error?.code ?? run.terminal.errorCode ?? "";
  // "cancelled" rather than "cancelled: cancelled" — the code repeats the status whenever
  // the cancellation was requested rather than caused, and saying it twice is noise.
  return code === "" || code === run.status
    ? run.status
    : `${run.status}: ${code}`;
}

export function MessageRow({ message }: { message: RenderedMessage }) {
  // Two shapes, by role (the sidebar owns the "who am I talking to / what thread"
  // chrome now, so rows carry no you/assistant label — the alignment says it):
  //
  //   - user → a right-aligned bubble capped at 2/3 width, like every chat app. The
  //     cap is what keeps a long paste from spanning the whole column while still
  //     reading as "the thing I said".
  //   - everything else (assistant, and the rare system/tool row) → full width, left.
  //     assistant renders markdown; system/tool keep a role label + plain text.
  if (message.role === "user") {
    return (
      <div className="flex justify-end">
        <article className="max-w-[66%] rounded-lg bg-stone-200/70 px-4 py-2.5">
          <p className="whitespace-pre-wrap break-words text-sm leading-relaxed">
            {message.text}
            {message.streaming ? (
              <span className="ml-0.5 animate-pulse">▍</span>
            ) : null}
          </p>
        </article>
      </div>
    );
  }

  const showLabel = message.role !== "assistant";
  return (
    <article className="rounded-lg border border-stone-200 bg-white px-4 py-3">
      {showLabel || message.note !== null ? (
        <header className="mb-1 flex items-baseline gap-2">
          {showLabel ? (
            <span className="text-xs font-medium uppercase tracking-wide text-stone-500">
              {message.role}
            </span>
          ) : null}
          {message.note !== null ? (
            <span className="text-xs text-amber-700">{message.note}</span>
          ) : null}
        </header>
      ) : null}

      {message.thinking !== "" ? (
        <details className="mb-2 text-xs text-stone-500">
          <summary className="cursor-pointer">thinking</summary>
          <pre className="mt-1 whitespace-pre-wrap font-sans">
            {message.thinking}
          </pre>
        </details>
      ) : null}

      {message.tools.length > 0 ? (
        <ul className="mb-2 flex flex-col gap-1">
          {message.tools.map((tool, index) => (
            <li
              key={`${message.key}:tool:${index}`}
              className="rounded border border-stone-200 bg-stone-50 px-2 py-1 text-xs"
            >
              <span className="font-mono">{tool.label}</span>
              <span className="ml-2 text-stone-500">{tool.state}</span>
              {tool.detail !== null ? (
                <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap font-mono text-[11px] text-stone-600">
                  {tool.detail}
                </pre>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}

      {message.role === "assistant" ? (
        <div>
          <Markdown text={message.text} />
          {message.streaming ? (
            <span className="animate-pulse text-stone-400">▍</span>
          ) : null}
        </div>
      ) : (
        <p className="whitespace-pre-wrap text-sm leading-relaxed">
          {message.text}
          {message.streaming ? (
            <span className="ml-0.5 animate-pulse">▍</span>
          ) : null}
        </p>
      )}
    </article>
  );
}
