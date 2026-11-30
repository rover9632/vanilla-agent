/**
 * Events → UI state (docs/plan.md §4's event contract, T5.4).
 *
 * A pure fold: `reduce(state, event)` returns a new state and never touches the
 * network, the clock, or the previous state object. That is the whole reason it is a
 * file rather than component logic — the three rules below are the ones the rest of the
 * system was designed around, and each one is only testable in isolation:
 *
 * 1. **Dedupe on `(run_id, seq)`** (§12's mitigation for "SSE 断线重放语义错乱"). A
 *    reconnect replays rows this client already rendered, so the fold has to be a no-op
 *    for them. It is O(1) rather than a Set of seen keys because §3's single-writer
 *    invariant makes `seq` monotonic per run: `sse.py` reads `event_log` in id order, and
 *    one run's rows are appended by one writer, so within a run id order *is* seq order.
 *    A frame at or below the run's high-water seq is therefore either a duplicate or a
 *    contradiction, and in both cases ignoring it is correct.
 * 2. **A terminal run event closes any still-open bubble as `aborted`.** This is the rule
 *    T4.5 and T5.1 explicitly handed here: `RunManager` does not know whether a message
 *    was opened, and `loop._finish` only emits `message.completed{status:"aborted"}` for
 *    the runs *it* terminated. A supervisor-stamped terminal state — process restart
 *    reclaim, a crash before the loop's own finalizer — has no such pair, and without this
 *    rule the panel hangs on an open bubble forever.
 * 3. **Joining a stream late must still render and close the text.** A reload reattaches
 *    with `?after=` past the `message.started` frame, so a delta with no open bubble opens
 *    an implicit one instead of dropping the characters on the floor.
 *
 * Payload shapes are narrowed here and nowhere else: `Event.payload` is
 * `Record<string, unknown>` in the generated types (T5.3 left it that way because the
 * producers emit plain dicts), so the accessors below are the one place a payload change
 * turns into a compile error or a failing reducer test.
 */

import type { Event, EventType, RunView } from "@/types/generated/api";

/** §4's state machine: `RUN_ACTIVE` then `RUN_TERMINAL`, six values, no `cancelling`. */
export type RunStatus = RunView["status"];
/** `RunView.status` ∪ "unknown": a stream joined mid-run may never carry `run.started`. */
export type KnownRunStatus = RunStatus | "unknown";

const ACTIVE_STATUSES: ReadonlySet<string> = new Set([
  "pending",
  "running",
  "awaiting_input",
]);

export function isActiveStatus(status: string): boolean {
  return ACTIVE_STATUSES.has(status);
}

/** §4's bubble states. `open` is the only one that is *not* a recorded fact. */
export type BubbleStatus = "open" | "completed" | "aborted";

/** One tool call, as far as M5 can see it (the cards themselves arrive with T6.8). */
export interface ToolCallUi {
  index: number;
  callId: string | null;
  name: string | null;
  /** Arguments as **text**, never parsed (§4: "工具参数全程是 JSON 文本"). Broken JSON is
   *  a loop-level failure to classify, not something the renderer gets to guess about. */
  args: string;
  status: "streaming" | "completed" | "failed";
  /** Result size, from `tool_call.completed`/`failed` (`chars`). */
  resultChars: number | null;
}

/** One assistant message as the stream shows it, before it becomes a history row. */
export interface BubbleUi {
  /** `${run_id}:${seq}` of the frame that opened it — a React key that survives replay. */
  key: string;
  runId: string;
  /** The `message.started` frame's run-local seq, for ordering within a run. */
  seq: number;
  turn: number | null;
  model: string | null;
  text: string;
  thinking: string;
  toolCalls: ToolCallUi[];
  status: BubbleStatus;
  /** Present once a `message.completed` carried a `message_id`, i.e. the moment the
   *  answer became a persisted row (§4: the aborted close has no message). */
  messageId: string | null;
  stopReason: string | null;
  /** Only ever set by rule 2 above, never by the server: why the bubble was closed
   *  without a `message.completed`. The UI says "interrupted" from this. */
  abortedReason: string | null;
  /** True when this bubble was opened by a delta rather than by `message.started` —
   *  its `turn`/`model` are unknown, which the UI shows as a partial answer. */
  implicit: boolean;
}

export interface UsageUi {
  inputTokens: number;
  outputTokens: number;
  cacheReadTokens: number;
  cacheWriteTokens: number;
  totalTokens: number;
}

/** The terminal frame, kept whole: `error_code` and `notes` are the difference between
 *  "cancelled" and "cancelled because the operator pressed stop twice". */
export interface TerminalUi {
  type: EventType;
  status: RunStatus;
  turns: number | null;
  messages: number | null;
  totalTokens: number | null;
  errorCode: string | null;
  notes: string[];
}

export interface RunUi {
  runId: string;
  status: KnownRunStatus;
  model: string | null;
  /** Run-local high-water mark — the dedupe key of rule 1. */
  lastSeq: number;
  /** Highest `event_log.id` applied for this run: what a re-attach asks for. */
  lastCursor: number;
  /** `event.seq > lastSeq + 1` happened: frames are missing, say so rather than
   *  silently showing a shorter answer (§12's "UI 丢字"). */
  gap: boolean;
  sawRunStarted: boolean;
  bubbles: BubbleUi[];
  usage: UsageUi | null;
  terminal: TerminalUi | null;
  /** §7's `error` signal — the last frame of a failed/cancelled run, carrying why. */
  error: { code: string; message: string } | null;
  /** `run.started.repair`: notes about the history this run was built from (§4). */
  notes: string[];
  /** Event types this build knows but does not model (M6+ tool/permission/hook
   *  vocabulary). Counted, never dropped silently, so a later milestone can see what
   *  an old client would have ignored. */
  ignored: Record<string, number>;
}

export interface ChatUiState {
  /** By run id. Insertion order is preserved in `order` because a thread stream
   *  interleaves runs and the panel renders them in the order they began. */
  runs: Record<string, RunUi>;
  order: string[];
  /** Highest `event_log.id` applied across every run: the reconnect position. */
  cursor: number;
  /** Events rejected by the envelope guard (`asEvent` already filtered those; this is
   *  events that parsed but named a run the fold cannot place, e.g. a missing id). */
  malformed: number;
}

export function emptyChat(): ChatUiState {
  return { runs: {}, order: [], cursor: 0, malformed: 0 };
}

// —— payload narrowing ————————————————————————————————————————————————————————

type Payload = Record<string, unknown>;

function asString(payload: Payload, key: string): string | null {
  const value = payload[key];
  return typeof value === "string" ? value : null;
}

function asNumber(payload: Payload, key: string): number | null {
  const value = payload[key];
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function asStringArray(payload: Payload, key: string): string[] {
  const value = payload[key];
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string");
}

// —— the fold —————————————————————————————————————————————————————————————————

/** Everything the panel renders, in one value. */
export function reduceAll(
  state: ChatUiState,
  events: Iterable<Event>,
): ChatUiState {
  let next = state;
  for (const event of events) next = reduce(next, event);
  return next;
}

/**
 * Apply one event. Returns the same object when the event changes nothing (a duplicate,
 * an unknown type, a comment frame) so React's identity check can skip a render.
 */
export function reduce(state: ChatUiState, event: Event): ChatUiState {
  if (typeof event.run_id !== "string" || event.run_id === "") {
    return { ...state, malformed: state.malformed + 1 };
  }
  const previous = state.runs[event.run_id];

  // Rule 1 — dedupe on (run_id, seq). The cursor still advances: `event_log.id` order is
  // the stream's own order, and a replayed row is *proof* that everything up to it was
  // read, so refusing to move the cursor backwards is all this guard needs to do.
  if (previous !== undefined && event.seq <= previous.lastSeq) {
    return state.cursor >= event.cursor
      ? state
      : bumpCursor(state, event.cursor);
  }

  const run = previous ?? newRun(event);
  const nextRun = applyToRun(run, event);
  const runs = { ...state.runs, [event.run_id]: nextRun };
  const order =
    previous === undefined ? [...state.order, event.run_id] : state.order;
  return {
    runs,
    order,
    cursor: Math.max(state.cursor, event.cursor),
    malformed: state.malformed,
  };
}

function newRun(event: Event): RunUi {
  return {
    runId: event.run_id,
    // A stream joined mid-run never sees `run.started`, and the row's status is not in
    // this stream (it is `run.status`, an internal-visibility row: §7's stream filter).
    // "unknown" is the honest value; the panel fills it from `GET /runs/{id}` if it needs
    // more than "is this run over".
    status: "unknown",
    model: null,
    lastSeq: 0,
    lastCursor: 0,
    gap: false,
    sawRunStarted: false,
    bubbles: [],
    usage: null,
    terminal: null,
    error: null,
    notes: [],
    ignored: {},
  };
}

function bumpCursor(state: ChatUiState, cursor: number): ChatUiState {
  return { ...state, cursor: Math.max(state.cursor, cursor) };
}

function applyToRun(run: RunUi, event: Event): RunUi {
  const payload: Payload = event.payload;
  const base: RunUi = {
    ...run,
    lastSeq: event.seq,
    lastCursor: Math.max(run.lastCursor, event.cursor),
    gap: run.gap || (run.sawRunStarted && event.seq > run.lastSeq + 1),
  };

  switch (event.type) {
    case "run.started": {
      return {
        ...base,
        status: "running",
        sawRunStarted: true,
        model: asString(payload, "model") ?? run.model,
        notes: asStringArray(payload, "repair"),
      };
    }
    case "run.status": {
      const status = asString(payload, "status");
      return {
        ...base,
        status: isRunStatus(status) ? status : base.status,
      };
    }
    case "message.started": {
      return {
        ...base,
        bubbles: [...base.bubbles, newBubble(event, payload, false)],
      };
    }
    case "text.delta":
    case "thinking.delta": {
      const text = asString(payload, "text") ?? "";
      const bubbles = ensureBubble(base.bubbles, event);
      const open = lastOpen(bubbles);
      if (open === null) return base;
      return {
        ...base,
        bubbles: bubbles.map((bubble) =>
          bubble.key !== open.key
            ? bubble
            : {
                ...bubble,
                text:
                  event.type === "text.delta"
                    ? bubble.text + text
                    : bubble.text,
                thinking:
                  event.type === "thinking.delta"
                    ? bubble.thinking + text
                    : bubble.thinking,
              },
        ),
      };
    }
    case "message.completed": {
      const status = asString(payload, "status");
      const bubbles = ensureBubble(base.bubbles, event);
      const open = lastOpen(bubbles);
      if (open === null) return base;
      return {
        ...base,
        bubbles: bubbles.map((bubble) =>
          bubble.key !== open.key
            ? bubble
            : {
                ...bubble,
                status: status === "aborted" ? "aborted" : "completed",
                messageId: asString(payload, "message_id"),
                stopReason: asString(payload, "stop"),
                // An aborted close carries a `reason` instead of a message id (§4: there
                // is no row, because a cancelled turn never persists its answer).
                abortedReason:
                  status === "aborted"
                    ? asString(payload, "reason")
                    : bubble.abortedReason,
              },
        ),
      };
    }
    case "tool_call.started": {
      const bubbles = ensureBubble(base.bubbles, event);
      const open = lastOpen(bubbles);
      if (open === null) return base;
      const index = asNumber(payload, "index") ?? open.toolCalls.length;
      const card: ToolCallUi = {
        index,
        callId: asString(payload, "call_id"),
        name: asString(payload, "name"),
        args: "",
        status: "streaming",
        resultChars: null,
      };
      return {
        ...base,
        bubbles: patch(bubbles, open.key, (bubble) => ({
          ...bubble,
          // One card per index (§4: the loop announces an index once); a repeat is the
          // same call restated, so keep the args we already have.
          toolCalls: bubble.toolCalls.some((c) => c.index === index)
            ? bubble.toolCalls
            : [...bubble.toolCalls, card],
        })),
      };
    }
    case "tool_call.args_delta": {
      const index = asNumber(payload, "index");
      const delta = asString(payload, "delta") ?? "";
      const bubbles = ensureBubble(base.bubbles, event);
      const open = lastOpen(bubbles);
      if (open === null || index === null) return base;
      const known = open.toolCalls.some((c) => c.index === index);
      return {
        ...base,
        bubbles: patch(bubbles, open.key, (bubble) => ({
          ...bubble,
          toolCalls: known
            ? bubble.toolCalls.map((c) =>
                c.index === index ? { ...c, args: c.args + delta } : c,
              )
            : [
                ...bubble.toolCalls,
                // Args before the announcement: the `started` frame is above our resume
                // cursor. Rule 3's shape — reconstruct what we can, keep the name unknown
                // rather than inventing one.
                {
                  index,
                  callId: null,
                  name: null,
                  args: delta,
                  status: "streaming",
                  resultChars: null,
                },
              ],
        })),
      };
    }
    case "tool_call.completed":
    case "tool_call.failed": {
      const callId = asString(payload, "call_id");
      const chars = asNumber(payload, "chars");
      const bubbles = base.bubbles;
      return {
        ...base,
        bubbles: bubbles.map((bubble) => ({
          ...bubble,
          toolCalls: bubble.toolCalls.map((card) =>
            card.callId !== null && card.callId === callId
              ? {
                  ...card,
                  status:
                    event.type === "tool_call.completed"
                      ? "completed"
                      : "failed",
                  resultChars: chars,
                  name: card.name ?? asString(payload, "name"),
                }
              : card,
          ),
        })),
      };
    }
    case "usage": {
      return {
        ...base,
        // Replacement, not accumulation: §4's `UsageDelta` is "absolute totals for this
        // request", and the loop emits one per turn for that turn's folded value. The
        // last frame is therefore the latest word, and summing them would double-bill.
        usage: {
          inputTokens: asNumber(payload, "input_tokens") ?? 0,
          outputTokens: asNumber(payload, "output_tokens") ?? 0,
          cacheReadTokens: asNumber(payload, "cache_read_tokens") ?? 0,
          cacheWriteTokens: asNumber(payload, "cache_write_tokens") ?? 0,
          totalTokens: asNumber(payload, "total_tokens") ?? 0,
        },
      };
    }
    case "error": {
      return {
        ...base,
        error: {
          code: asString(payload, "code") ?? "unknown",
          message: asString(payload, "message") ?? "",
        },
      };
    }
    case "run.finished":
    case "run.failed":
    case "run.cancelled": {
      const status = asString(payload, "status");
      const terminal: TerminalUi = {
        type: event.type,
        status: isRunStatus(status)
          ? status
          : fallbackTerminalStatus(event.type),
        turns: asNumber(payload, "turns"),
        messages: asNumber(payload, "messages"),
        totalTokens: asNumber(payload, "total_tokens"),
        errorCode: asString(payload, "error_code"),
        notes: asStringArray(payload, "notes"),
      };
      // Rule 2, the handoff from T4.5/T5.1: whatever is still open at the terminal frame
      // was never closed by a `message.completed`, so it is aborted *here*. The order is
      // not a guess — `sse.py` reads one `event_log` in id order, so if the pair existed
      // the completed frame arrived first.
      const bubbles = base.bubbles.map((bubble) =>
        bubble.status !== "open"
          ? bubble
          : {
              ...bubble,
              status: "aborted" as const,
              abortedReason:
                bubble.abortedReason ?? terminal.errorCode ?? terminal.status,
            },
      );
      return { ...base, status: terminal.status, terminal, bubbles };
    }
    case "heartbeat": {
      // §7's durable heartbeat, if a deployment ever writes one: liveness only.
      return base;
    }
    default: {
      // M6+ vocabulary (tool/permission/interrupt/hook/subagent/context.*), or a type
      // added after this build. Counted, not rendered, and never fatal — a stream that
      // carries a frame the panel does not know must still show the answer.
      return {
        ...base,
        ignored: {
          ...run.ignored,
          [event.type]: (run.ignored[event.type] ?? 0) + 1,
        },
      };
    }
  }
}

function isRunStatus(value: string | null): value is RunStatus {
  return (
    value === "pending" ||
    value === "running" ||
    value === "awaiting_input" ||
    value === "completed" ||
    value === "failed" ||
    value === "cancelled"
  );
}

/** A terminal frame whose `status` field is missing or foreign still ends the run, and
 *  the event type is a better witness than nothing. */
function fallbackTerminalStatus(type: EventType): RunStatus {
  if (type === "run.finished") return "completed";
  if (type === "run.cancelled") return "cancelled";
  return "failed";
}

function newBubble(
  event: Event,
  payload: Payload,
  implicit: boolean,
): BubbleUi {
  return {
    key: `${event.run_id}:${event.seq}`,
    runId: event.run_id,
    seq: event.seq,
    turn: asNumber(payload, "turn"),
    model: asString(payload, "model"),
    text: "",
    thinking: "",
    toolCalls: [],
    status: "open",
    messageId: null,
    stopReason: null,
    abortedReason: null,
    implicit,
  };
}

/** The bubble a content frame belongs to: the last one still open, else an implicit one
 *  (rule 3 — our resume cursor is above the `message.started` that opened it). */
function ensureBubble(bubbles: BubbleUi[], event: Event): BubbleUi[] {
  return lastOpen(bubbles) !== null
    ? bubbles
    : [...bubbles, newBubble(event, {}, true)];
}

function lastOpen(bubbles: BubbleUi[]): BubbleUi | null {
  for (let i = bubbles.length - 1; i >= 0; i -= 1) {
    if (bubbles[i].status === "open") return bubbles[i];
  }
  return null;
}

function patch(
  bubbles: BubbleUi[],
  key: string,
  fn: (bubble: BubbleUi) => BubbleUi,
): BubbleUi[] {
  return bubbles.map((bubble) => (bubble.key === key ? fn(bubble) : bubble));
}

// —— reads the components make ——————————————————————————————————————————————————

/** Runs in the order their first frame arrived — what the transcript renders. */
export function runs(state: ChatUiState): RunUi[] {
  return state.order.map((runId) => state.runs[runId]);
}

/** The whole run's answer: what the providers call `final_text` (§4's LoopResult). */
export function runText(run: RunUi): string {
  return run.bubbles.map((bubble) => bubble.text).join("");
}

/** A run the panel should still be listening to (§7's 断开 ≠ 取消: closing the stream is
 *  not closing the run, so "is it over" is a question about the run, not the socket). */
export function isRunOver(run: RunUi): boolean {
  return run.terminal !== null;
}
