import { Markdown } from "@/components/Markdown";
import { attachmentUrl } from "@/lib/api";
import type {
  PlainItem,
  RenderedAttachment,
  RenderedTool,
  RenderedTurn,
  SubState,
  SubTrace,
  TranscriptItem,
  TurnItem,
} from "@/lib/transcript";
import type { ToolState } from "@/lib/transcript";

/**
 * The transcript's two row shapes, and the markup only (T6.9).
 *
 * Why the normalizing lives in `lib/transcript.ts` and not here: a message arrives either
 * as a persisted history row (`MessageView`, from `GET /threads/{id}/messages`) or as a
 * live bubble (from the event fold), and joining a tool call to its answer and grouping a
 * run's turns are rules, not layout. As rules they belong beside the reducer's rules —
 * testable without a DOM, since this project renders in tests through `react-dom/server`
 * and asserts on the markup string.
 *
 * Two shapes:
 *
 *   - **user / system** → a plain row. The user's own text is right-aligned, capped at 2/3
 *     width, and never run through markdown: the model is the markdown author of this
 *     conversation, and echoing a user's paste back through a parser can promote their
 *     `# comment` line to a heading.
 *   - **one assistant turn-group** → a card holding the whole reply to one input: a
 *     collapsible `process` region (thinking, intermediate text, one line per tool call) and
 *     the final answer in the card body.
 *
 * There is still no `dangerouslySetInnerHTML` in this file, and no route to it —
 * `react-markdown` drops raw HTML unless `rehype-raw` is added, which it deliberately is not.
 */

export type { ToolState, RenderedTool } from "@/lib/transcript";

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

/** The subagent block's state words (T10.4a). Wider than {@link STATE_WORDS}: `timeout`
 *  is a delegation's own ending (the parent gave up on the child), and `running` is its
 *  live state — neither is a tool-call outcome. */
const SUB_STATE_WORDS: Record<SubState, string> = {
  running: "running",
  completed: "done",
  failed: "failed",
  cancelled: "cancelled",
  timeout: "timed out",
};

/** "1 tool call" / "4 tool calls": the region names its contents, so it has to count them
 *  in the same number. */
function plural(count: number, noun: string): string {
  return count === 1 ? `1 ${noun}` : `${count} ${noun}s`;
}

export function MessageRow({
  item,
  threadId = null,
}: {
  item: TranscriptItem;
  /** Needed only for a user row's attachment thumbnails (the bytes endpoint is
   *  thread-scoped). `null` renders attachments as name chips — degraded, never
   *  broken. */
  threadId?: string | null;
}) {
  return item.kind === "plain" ? (
    <PlainRow item={item} threadId={threadId} />
  ) : (
    <TurnCard item={item} />
  );
}

/** "18 KB" / "2.4 MB": one decimal below 10 MB, none above — chip space is
 *  scarce and nobody picks a file by its third significant digit. */
function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  const mb = bytes / (1024 * 1024);
  return mb < 10 ? `${mb.toFixed(1)} MB` : `${Math.round(mb)} MB`;
}

function AttachmentChips({
  attachments,
  threadId,
}: {
  attachments: RenderedAttachment[];
  threadId: string | null;
}) {
  if (attachments.length === 0) return null;
  return (
    <div className="mb-1.5 flex flex-wrap justify-end gap-1.5">
      {attachments.map((attachment, index) => {
        const label =
          attachment.size === null
            ? attachment.name
            : `${attachment.name} · ${formatSize(attachment.size)}`;
        if (
          attachment.isImage &&
          attachment.attachmentId !== null &&
          threadId !== null
        ) {
          return (
            <a
              key={`${attachment.attachmentId ?? "att"}-${index}`}
              href={attachmentUrl(threadId, attachment.attachmentId)}
              className="block overflow-hidden rounded-md border border-stone-300/60"
              title={label}
            >
              {/* The endpoint is cookie-authed and same-origin, so an <img>
                  needs no token; it 404s honestly if the workspace file is
                  gone (ADR-016's mutability), and alt text carries the name. */}
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={attachmentUrl(threadId, attachment.attachmentId)}
                alt={attachment.name}
                loading="lazy"
                className="max-h-40 max-w-full object-contain"
              />
            </a>
          );
        }
        return (
          <span
            key={`${attachment.attachmentId ?? "att"}-${index}`}
            className="rounded-md border border-stone-300/60 bg-white/70 px-2 py-1 text-[11px] text-stone-600"
            title={attachment.mediaType ?? undefined}
          >
            📎 {label}
          </span>
        );
      })}
    </div>
  );
}

function PlainRow({
  item,
  threadId,
}: {
  item: PlainItem;
  threadId: string | null;
}) {
  // The sidebar owns "who am I talking to / what thread", so a user row carries no "you"
  // label — the alignment says it. A system row keeps its label: it is not the reader's own
  // words, and nothing about its position claims otherwise.
  if (item.role === "user") {
    return (
      <div className="flex flex-col gap-1">
        {/* The instant travels on the row (the service's wall-clock suffix, stripped
            from the bubble text by `transcript.ts`) and is shown *above* it, centered
            against the full message column — the bubble stays the user's words, right
            aligned as always. `null` means no stamp, or a previous user row within the
            shared-timestamp gap: one line for a burst of messages. */}
        {item.timeLabel !== null ? (
          <p className="text-center text-[11px] text-stone-400">
            {item.timeLabel}
          </p>
        ) : null}
        {/* `justify-end` keeps the row right-aligned (the only "this is yours" cue the row
            carries); the note line hangs under the bubble rather than beside it, so a wide
            note cannot push the sentence off the edge. */}
        <div className="flex justify-end">
          <div className="flex max-w-[66%] flex-col items-end gap-1">
            <AttachmentChips
              attachments={item.attachments}
              threadId={threadId}
            />
            <article className="rounded-lg bg-stone-200/70 px-4 py-2.5">
              <p className="whitespace-pre-wrap break-words text-sm leading-relaxed">
                {item.text}
                {item.streaming ? (
                  <span className="ml-0.5 animate-pulse">▍</span>
                ) : null}
              </p>
            </article>
            {/* A steering note says what happened to it (T8.6): the row alone cannot tell a
                reader whether the agent read the interruption or finished before it got there.
                An ordinary user row has no note, so nothing extra is drawn. */}
            {item.note !== null ? (
              <p className="pr-1 text-[11px] text-stone-500">{item.note}</p>
            ) : null}
          </div>
        </div>
      </div>
    );
  }
  return (
    <article className="rounded-lg border border-stone-200 bg-white px-4 py-3">
      {item.note !== null ? (
        <header className="mb-1 text-xs text-amber-700">{item.note}</header>
      ) : null}
      <p className="whitespace-pre-wrap text-sm leading-relaxed">{item.text}</p>
    </article>
  );
}

/**
 * One card = one user input's whole reply.
 *
 * The answer is the last turn that has text; everything before it — every earlier turn's
 * thinking, text, and tool calls, plus the answer turn's own thinking and calls — is
 * process. That split is what keeps a three-turn tool run readable: the reader asked a
 * question and gets an answer, and the work is one click away rather than three cards deep.
 */
function TurnCard({ item }: { item: TurnItem }) {
  const turns = item.turns;
  const answer = answerTurn(turns);
  const toolCount = turns.reduce((total, turn) => total + turn.tools.length, 0);
  const hasProcess = turns.some(
    (turn) =>
      turn.thinking !== "" ||
      turn.tools.length > 0 ||
      (turn !== answer && turn.text !== ""),
  );
  // A region earns its summary line only when there is more than one thing to summarize.
  // A card whose whole process is one thinking block gets that block directly: wrapping a
  // collapse inside a collapse reads as "process · 1 turns · 0 tool calls" over the same
  // `thinking` the pre-T6.9 row already showed, which is chrome describing chrome.
  const regioned = hasProcess && (turns.length > 1 || toolCount > 0);

  if (!hasProcess && answer === null) {
    // Nothing to show: an empty row the loop persisted (or an aborted turn with no text).
    // The card's note, when there is one, is still worth a line — but not a frame around
    // nothing, which reads as a broken message rather than an empty one.
    return item.note === null ? null : (
      <article className="rounded-lg border border-stone-200 bg-white px-4 py-3">
        <header className="text-xs text-amber-700">{item.note}</header>
      </article>
    );
  }

  return (
    <article className="rounded-lg border border-stone-200 bg-white px-4 py-3">
      {item.note !== null ? (
        <header className="mb-1 text-xs text-amber-700">{item.note}</header>
      ) : null}

      {regioned ? (
        <ProcessRegion
          item={item}
          answer={answer}
          toolCount={toolCount}
          multiTurn={turns.length > 1}
        />
      ) : hasProcess ? (
        <TurnProcess turn={turns[0]} isAnswer multiTurn={false} />
      ) : null}

      {answer !== null ? (
        <div>
          <Markdown text={answer.text} />
          {answer.streaming ? (
            <span className="animate-pulse text-stone-400">▍</span>
          ) : null}
        </div>
      ) : null}

      {/* Rule 4's last tier: delegations of this run whose parent `task` call is not on
          this card (its row is above the loaded page, or the started frame never
          landed). Tail rather than top-level: they belong to this input's work, and a
          dropped subagent is a record silently missing. */}
      {item.subs !== undefined && item.subs.length > 0 ? (
        <div className="mt-2 flex flex-col gap-1.5">
          {item.subs.map((sub, index) => (
            <SubBlock key={`${item.key}:tail:${index}`} sub={sub} />
          ))}
        </div>
      ) : null}
    </article>
  );
}

/**
 * The turn whose text is the card's answer: the last one that said anything.
 *
 * Not simply "the last turn", because a run is mid-flight more often than it is finished:
 * turn 1 has text and a tool call, turn 2 has opened and streamed only thinking so far.
 * Taking the last *spoken* turn keeps that sentence in the body while the next one is
 * written, instead of blanking the answer area every time a turn closes. When turn 2 does
 * say something, it takes the slot and turn 1's line moves into the process region — one
 * swap, in the direction the reader is already expecting.
 */
function answerTurn(turns: RenderedTurn[]): RenderedTurn | null {
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    if (turns[i].text !== "") return turns[i];
  }
  return null;
}

function ProcessRegion({
  item,
  answer,
  toolCount,
  multiTurn,
}: {
  item: TurnItem;
  answer: RenderedTurn | null;
  toolCount: number;
  multiTurn: boolean;
}) {
  // Open while the run is working and while anything went wrong, shut when it is over and
  // clean: watching the tools fire is the point of a live transcript, and reading why a call
  // was refused should not take a click. Nothing is withheld either way — only ordered.
  //
  // `open` is derived, so a reader who collapses the region mid-stream gets it reopened by
  // the next delta. That is the cost of "close when it is done" being a rule instead of a
  // click; the one-line change is to seed `useState` from this value and let the browser own
  // it afterwards.
  const open =
    item.streaming ||
    item.note !== null ||
    item.turns.some(
      (turn) =>
        turn.note !== null ||
        turn.tools.some((tool) => tool.state !== "completed"),
    );
  return (
    <details open={open} className="mb-2 text-xs text-stone-500">
      <summary className="cursor-pointer">
        process · {plural(item.turns.length, "turn")} ·{" "}
        {plural(toolCount, "tool call")}
      </summary>
      <div className="mt-1.5 flex flex-col gap-1.5 border-l border-stone-200 pl-3">
        {item.turns.map((turn) => (
          <TurnProcess
            key={turn.key}
            turn={turn}
            isAnswer={turn === answer}
            multiTurn={multiTurn}
          />
        ))}
      </div>
    </details>
  );
}

/** One turn's contribution to the process region, in the order it happened. */
function TurnProcess({
  turn,
  isAnswer,
  multiTurn,
}: {
  turn: RenderedTurn;
  isAnswer: boolean;
  multiTurn: boolean;
}) {
  return (
    <div className="flex flex-col gap-1.5">
      {turn.note !== null ? (
        <p className="text-xs text-amber-700">{turn.note}</p>
      ) : null}

      {turn.thinking !== "" ? (
        <details className="text-xs text-stone-500">
          <summary className="cursor-pointer">
            {multiTurn ? `thinking · turn ${turn.turn}` : "thinking"}
          </summary>
          <pre className="mt-1 whitespace-pre-wrap font-sans">
            {turn.thinking}
          </pre>
        </details>
      ) : null}

      {/* The model's own lead-in to a tool call stays readable but recedes: it is the same
          kind of text as the answer, and rendering it at answer weight is what made a
          multi-turn run read as several unrelated messages. */}
      {!isAnswer && turn.text !== "" ? (
        <div className="text-stone-600">
          <Markdown text={turn.text} />
        </div>
      ) : null}

      {turn.tools.length > 0 ? (
        <ul className="flex flex-col gap-1">
          {turn.tools.map((tool, index) => (
            <li
              key={`${turn.key}:tool:${index}`}
              className="rounded border border-stone-200 bg-stone-50 px-2 py-1 text-xs"
            >
              <ToolCard tool={tool} />
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

function ToolCard({ tool }: { tool: RenderedTool }) {
  // One line per call, start to finish (T6.9): the role rides in front of the name, so the
  // persisted `role='tool'` row needs no row of its own to be legible.
  const open = tool.state !== "completed";
  const bounded =
    tool.chars !== null &&
    tool.result !== null &&
    tool.result.length < tool.chars;
  return (
    <details open={open}>
      <summary className="flex cursor-pointer items-baseline gap-2">
        <span>
          <span className="text-stone-400">tool:</span>{" "}
          <span className="font-mono font-medium text-stone-700">
            {tool.label}
          </span>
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
      {/* The delegation, folded one level deeper inside its own call card (T10.4a). A
          `task` call with no attributable child renders exactly as any other tool. */}
      {tool.sub !== undefined ? <SubBlock sub={tool.sub} /> : null}
    </details>
  );
}

/**
 * One subagent run, collapsed inside its parent's `task` card (T10.4a).
 *
 * The same collapsible idiom the process region uses — summary names its contents, the
 * body is one indentation level in — so a delegation reads as "this call spawned that
 * work" rather than a foreign card. The header states what the durable record knows: the
 * agent name and ending, its turn count, and how many tool calls it made underneath.
 *
 * `open` follows the process region's rule: a running or failed delegation is open (the
 * reader wants to see a subagent work, and to see why it stopped), a clean one is shut.
 * Grandchildren fall out recursively: a `task` tool inside `sub.process` renders its own
 * `SubBlock` through `TurnProcess` → `ToolCard`.
 */
function SubBlock({ sub }: { sub: SubTrace }) {
  const toolCount = sub.process.reduce(
    (total, turn) => total + turn.tools.length,
    0,
  );
  const open = sub.streaming || sub.state !== "completed";
  return (
    <details open={open} className="mt-1.5 border-l border-stone-200 pl-3">
      <summary className="flex cursor-pointer items-baseline gap-2 text-stone-500">
        <span className="font-medium text-stone-600">
          subagent · {sub.agent}
        </span>
        <span
          className={
            sub.state === "running"
              ? "text-stone-400"
              : sub.state === "completed"
                ? "text-stone-500"
                : "text-amber-700"
          }
        >
          {SUB_STATE_WORDS[sub.state]}
        </span>
        <span className="text-[11px] text-stone-400">
          {plural(sub.turnCount ?? sub.process.length, "turn")} ·{" "}
          {plural(toolCount, "tool call")}
        </span>
      </summary>
      <div className="mt-1.5 flex flex-col gap-1.5">
        {sub.process.map((turn) => (
          // Every turn here is process — the child's "answer" reaches the reader as this
          // card's result, so nothing in the block gets the card-body treatment.
          <TurnProcess
            key={turn.key}
            turn={turn}
            isAnswer={false}
            multiTurn={sub.process.length > 1}
          />
        ))}
      </div>
    </details>
  );
}
