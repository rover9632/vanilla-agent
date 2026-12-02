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

/** The states a tool card can show. `streaming` is the fold's own state (no terminal
 *  frame yet); the rest are the wire's `tool_call.*` payload `status`, which is why
 *  `denied` and `cancelled` are separate from `failed` rather than collapsed into it: a
 *  rule that stopped a call and a call that broke are different things to tell a user,
 *  and both arrive on the same event type. */
export type ToolState =
  "streaming" | "completed" | "failed" | "denied" | "cancelled";

export interface RenderedTool {
  /** The tool name, or a placeholder when the stream never carried one (a card
   *  reconstructed from argument fragments below our resume cursor — reducer rule 3). */
  label: string;
  state: ToolState;
  /** The arguments as JSON **text**, never parsed: a partial fragment is not a value, and
   *  guessing at one here would mean the card and the model disagree about what was asked
   *  for. */
  args: string | null;
  /** What it returned: the stream's bounded preview while the run is live, the persisted
   *  part's content in history. `null` until either exists. */
  result: string | null;
  /** The whole result's length, when known — what makes a bounded `result` say so. */
  chars: number | null;
  /** Machine-readable reason for a non-success (`app.tools.base.ToolFailure`), shown next
   *  to the state word so a `timeout` and a `sandbox_unavailable` are distinguishable
   *  without reading prose. */
  code: string | null;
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
        // History has no "in flight" state: a row exists, so the call ended. What it
        // ended *as* comes from the matching `tool_result` part below, and until then
        // "completed" is the honest default for a row the run managed to persist.
        state: "completed",
        args: field("arguments"),
        result: null,
        chars: null,
        code: null,
      });
      return;
    }
    case "tool_result": {
      const ok = payload["ok"];
      const content = field("content");
      tools.push({
        label: field("name") ?? "tool result",
        state: ok === false ? "failed" : "completed",
        args: null,
        result: content,
        chars: content === null ? null : content.length,
        // Not in the stored payload: the classification is the *event's* job (T6.8), and
        // the row that keeps it is `tool_call` — read by the trace view (T10.4), not by a
        // chat transcript that already shows the sentence.
        code: null,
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
      args: call.args === "" ? null : call.args,
      result: call.preview,
      chars: call.resultChars,
      code: call.code,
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
              <ToolCard tool={tool} />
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

/** The state word a card shows. `code` rides along because "failed" alone does not
 *  distinguish a timeout from a deployment with no sandbox, and reading the tool's own
 *  sentence to find out is the thing the code exists to avoid. */
const STATE_WORDS: Record<ToolState, string> = {
  streaming: "running",
  completed: "done",
  failed: "failed",
  denied: "denied",
  cancelled: "cancelled",
};

function ToolCard({ tool }: { tool: RenderedTool }) {
  // Open when the call did not succeed, collapsed when it did: an unexplained refusal is
  // what a user needs without clicking, while a row of successful `read_file` cards should
  // not turn the transcript into a wall of output. Nothing is withheld either way — only
  // ordered — since both bodies are one click away.
  const open = tool.state !== "completed";
  const bounded =
    tool.chars !== null &&
    tool.result !== null &&
    tool.result.length < tool.chars;
  return (
    <details open={open}>
      <summary className="flex cursor-pointer items-baseline gap-2">
        <span className="font-mono font-medium text-stone-700">
          {tool.label}
        </span>
        <span
          className={
            tool.state === "streaming"
              ? "text-stone-400"
              : tool.state === "completed"
                ? "text-stone-500"
                : "text-amber-700"
          }
        >
          {STATE_WORDS[tool.state]}
        </span>
        {tool.code !== null ? (
          <span className="font-mono text-[11px] text-stone-500">
            {tool.code}
          </span>
        ) : null}
        {bounded ? (
          <span className="text-[11px] text-stone-400">
            {tool.result === null ? 0 : tool.result.length} of {tool.chars}{" "}
            characters
          </span>
        ) : null}
      </summary>
      {tool.args !== null ? (
        <div className="mt-1">
          <div className="text-[11px] uppercase tracking-wide text-stone-400">
            arguments
          </div>
          <pre className="max-h-40 overflow-auto whitespace-pre-wrap font-mono text-[11px] text-stone-600">
            {tool.args}
          </pre>
        </div>
      ) : null}
      {tool.result !== null ? (
        <div className="mt-1">
          <div className="text-[11px] uppercase tracking-wide text-stone-400">
            result
          </div>
          <pre className="max-h-60 overflow-auto whitespace-pre-wrap font-mono text-[11px] text-stone-600">
            {tool.result}
          </pre>
        </div>
      ) : null}
    </details>
  );
}
