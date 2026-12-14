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
 * turns into a compile error or a failing reducer test. Since T6.8 the four
 * `tool_call.*` payloads are generated types as well — the loop builds them from
 * pydantic models (`app.agent.events`), so `scripts/gen_typescript.py` exports the shape
 * and the readers below return it. The accessors are still doing the runtime narrowing
 * (an envelope is JSON from a socket); what changed is that a *renamed or dropped* field
 * is now a compile error rather than a silently `null` card.
 */

import type {
  Event,
  EventType,
  Interrupt,
  MessageSteeredPayload,
  RunView,
  SubagentFinishedPayload,
  ToolArgsDeltaPayload,
  ToolCallOutcomePayload,
  ToolCallStartedPayload,
} from "@/types/generated/api";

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

/** One tool call, as far as the stream shows it (T6.8 renders it as a card). */
export interface ToolCallUi {
  index: number;
  callId: string | null;
  name: string | null;
  /** Arguments as **text**, never parsed (§4: "工具参数全程是 JSON 文本"). Broken JSON is
   *  a loop-level failure to classify, not something the renderer gets to guess about. */
  args: string;
  /** `streaming` is the reducer's own state (no terminal frame yet); the other three are
   *  the wire's, and `denied`/`cancelled` are *not* `failed` — a call a rule stopped and a
   *  call that broke are different sentences to show a user, so the distinction survives
   *  the fold instead of collapsing at the event type. */
  status: "streaming" | "completed" | "failed" | "denied" | "cancelled";
  /** Result size, from `tool_call.completed`/`failed` (`chars`). The whole answer's
   *  length, which is what makes `preview`'s bound legible ("2,000 of 41,902"). */
  resultChars: number | null;
  /** Machine-readable reason for a non-success (`app.tools.base.ToolFailure`), e.g.
   *  `timeout`, `disabled_tool`, `sandbox_unavailable`. `null` on success: the backend
   *  refuses to emit a failure without a code, so a non-null-free failure means the wire
   *  changed under us, which a renderer should show as-is rather than guess at. */
  code: string | null;
  /** The bounded head of the result, straight off the stream. A live card would otherwise
   *  show nothing until the run's terminal frame triggers the history refetch — and a
   *  multi-turn run can take minutes to get there. */
  preview: string | null;
  /** Set when the full output overflowed the tool's budget and was spilled (§T6.2), i.e.
   *  when there is more to read than `preview` holds. */
  artifactId: string | null;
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

/** One HITL wait, as the stream announced it (T8.5). The *content* of the wait is not
 *  here on purpose: `interrupt.raised` carries the prompt, but the card renders the row
 *  from `GET /interrupts`, because a queue read is the only source that also learns about
 *  a wait this stream never announced (boot expires pending rows silently — T8.1). */
export interface InterruptUi {
  id: string;
  /** `null` for a `resolved` frame that arrived without its `raised` (a stream joined
   *  mid-run): the ending is still worth folding, and the kind is simply unknown. */
  type: Interrupt["type"] | null;
  status: "pending" | "resolved" | "expired" | "cancelled";
}

/** One delegation this run opened (T10.3), by the child run's id.
 *
 *  Folded from the parent's own `subagent.started`/`subagent.finished` frames — both are
 *  authored by the *parent*, because the child's frames are its own to write (§3
 *  invariant #1: one writer per `seq` series). The child's frames arrive on this same
 *  stream carrying `source_run_id`, which is how the two are joined. This record is the
 *  LIVE half of the nesting `lib/transcript.ts` draws under each `task` card (T10.4a);
 *  the durable half is the parent's tool row header, because event rows will be
 *  retention-trimmed (T13.5) and this fold only exists while a stream fed it.
 */
export interface DelegationUi {
  /** The child run's id — the value its frames carry in `source_run_id`. */
  runId: string;
  /** The `config/agents/<name>.md` name, as a label. */
  agent: string;
  /** The parent's `task` call id, when the started frame carried one: the join key a
   *  card hangs under. Absent = unknown, never "no call". */
  callId: string | null;
  /** 1 for the run the user is watching, 2 for a child's child. */
  depth: number;
  /** `"running"` until the finished frame lands; then the delegation's own outcome,
   *  which is the parent's reading of it — a child that answered after the parent gave
   *  up is `timeout` here and `completed` on its own run. */
  status: "running" | DelegationStatus;
  code: string | null;
}

/** `SubagentFinishedPayload.status` from the generated types (T5.3's one definition). */
export type DelegationStatus = SubagentFinishedPayload["status"];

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
  /** Steering notes this run has read: `message_id` → the turn that carried it (T8.6).
   *  Absent key = queued but not read yet. Content never comes from here: the row holds the
   *  text and this map only says whether the model has been given it, which is the one fact
   *  that exists on the stream and nowhere else. */
  steers: Record<string, number>;
  /** Waits this run announced, by interrupt id. Drives "the run is waiting on you" and the
   *  queue re-read; never the badge count, and never the card's content. */
  interrupts: Record<string, InterruptUi>;
  /** The run that delegated *this* one, from the first frame's `source_run_id` (T10.3), or
   *  `null` for a run the user started. Not re-read per frame: the child's id never changes
   *  mid-run, and a stream joined late sees it on every frame anyway. A delegated run is kept
   *  in the fold (its waits must reach the approval tray) but stays out of `order`, so the
   *  transcript does not splice a subagent's inner monologue between the user's own turns —
   *  the same split `MessageRepo.list(root_runs_only=True)` makes for the model's history. */
  parentRunId: string | null;
  /** Delegations this run opened, by child run id. Empty for every run that was not asked to
   *  delegate, which is the common case and costs nothing to represent. */
  delegations: Record<string, DelegationUi>;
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

/**
 * The four `tool_call.*` readers, each returning the *generated* payload type.
 *
 * Declaring the return type is the drift check: the literal below has to satisfy
 * `ToolCallOutcomePayload` exactly, so renaming a field in `app.agent.events` and running
 * `make gen-ts` becomes a compile error here instead of a card that silently renders
 * `undefined`. The runtime narrowing stays, because a payload from a socket is JSON — an
 * older server (or a frame this build does not model) may omit a field it declares.
 */
function startedPayload(payload: Payload): ToolCallStartedPayload {
  return {
    // `index` is the card's key; a frame without one can still be placed at the first
    // slot, which is what a gateway that omits `index` means (the client normalizes it).
    index: asNumber(payload, "index") ?? 0,
    call_id: asString(payload, "call_id"),
    name: asString(payload, "name"),
  };
}

/** The `message.steered` reader: which rows crossed into the model's context, and at which
 *  turn. A payload that names no row is treated as no frame at all — a note marked read by
 *  an empty list would be a lie about the one thing this map exists to state. */
function steeredPayload(
  payload: Payload,
): Pick<MessageSteeredPayload, "turn" | "chars"> & { message_ids: string[] } {
  // `message_ids` is a non-empty tuple in the generated type; the reader returns the plain
  // array it actually narrowed and the caller refuses the empty case, so the "at least one"
  // promise stays the producer's claim rather than an `as` here.
  return {
    turn: asNumber(payload, "turn") ?? 0,
    message_ids: asStringArray(payload, "message_ids"),
    chars: asNumber(payload, "chars") ?? 0,
  };
}

function argsDeltaPayload(payload: Payload): ToolArgsDeltaPayload {
  return {
    index: asNumber(payload, "index") ?? 0,
    delta: asString(payload, "delta") ?? "",
  };
}

function outcomePayload(
  payload: Payload,
  kind: "completed" | "failed",
): ToolCallOutcomePayload {
  return {
    call_id: asString(payload, "call_id") ?? "",
    name: asString(payload, "name") ?? "",
    // The payload's own `status` wins (it is what separates `denied` from `failed`); the
    // event type is only the fallback for a frame that carries none, which is what a
    // server from before this field looked like. Defaulting to "completed" here would
    // render an explicit `tool_call.failed` as a success — the one mistake this reader
    // must not make.
    status:
      asCallStatus(payload, "status") ??
      (kind === "completed" ? "completed" : "failed"),
    chars: asNumber(payload, "chars") ?? 0,
    // The generated type is a closed union, and a server ahead of this build may send a
    // code this client has never seen. Rendering an unknown code verbatim beats dropping
    // it — "failed: sandbox_capacity" is still a better card than "failed" — so the value
    // is widened here and `ToolCallUi.code` stays `string | null`. The narrowing above
    // (`status`) is *not* widened: the card's colour has to come from a known set.
    code: asString(payload, "code") as ToolCallOutcomePayload["code"],
    preview: asString(payload, "preview"),
    artifact_id: asString(payload, "artifact_id"),
  };
}

/**
 * The interrupt kind and ending, narrowed rather than trusted.
 *
 * Both mirror a closed vocabulary the server also enforces (`hitl/prompts.py::INTERRUPT_TYPES`
 * and `InterruptService`'s three terminal states), and the `interrupt.*` payloads are typed
 * models on the wire (`InterruptRaisedPayload` / `InterruptResolvedPayload`) — so a rename
 * there is a `make gen-ts` diff, while these two guards are what stops a foreign value from
 * becoming a card state here.
 */
function asInterruptType(payload: Payload): Interrupt["type"] | null {
  const value = payload["type"];
  return value === "permission" ||
    value === "question" ||
    value === "plan_approval" ||
    value === "elicitation"
    ? value
    : null;
}

function asInterruptStatus(payload: Payload): InterruptUi["status"] | null {
  const value = payload["status"];
  return value === "resolved" || value === "expired" || value === "cancelled"
    ? value
    : null;
}

/** The four terminal statuses, narrowed from a string rather than trusted. */
function asCallStatus(
  payload: Payload,
  key: string,
): ToolCallOutcomePayload["status"] | null {
  const value = payload[key];
  return value === "completed" ||
    value === "failed" ||
    value === "denied" ||
    value === "cancelled"
    ? value
    : null;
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
  // A delegated run joins the fold and not the transcript (T10.3): a subagent's frames are
  // the thread's record — its approval must reach the tray, and T10.4 must be able to draw it —
  // but they are not the conversation the user is having, which is exactly the split the
  // backend made for the model's history (`MessageRepo.list(root_runs_only=True)`,
  // `RunRepo.active_for(root_only=True)`). Rendering them at top level would splice a
  // delegation's inner monologue between the user's own turns.
  const order =
    previous === undefined && nextRun.parentRunId === null
      ? [...state.order, event.run_id]
      : state.order;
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
    steers: {},
    interrupts: {},
    // T10.3: the join key lives on the envelope, so a run created by a *child's* first frame
    // is already marked as delegated — no `subagent.started` required (a stream may join after
    // it, and rule 3 says a late join still renders).
    parentRunId: asSourceRun(event),
    delegations: {},
    ignored: {},
  };
}

/** `Event.source_run_id`, narrowed: the delegating run, or `null`.
 *
 *  An empty string is read as absent rather than as an id: the envelope always carries the
 *  key (`null`, not omitted — T5.1's contract), so anything else this field can be is a
 *  producer bug, and a fold that invented a parent run from `""` would hide it. */
function asSourceRun(event: Event): string | null {
  const value: unknown = (event as { source_run_id?: unknown }).source_run_id;
  return typeof value === "string" && value !== "" ? value : null;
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
    case "message.steered": {
      // T8.6: the run read these notes at this boundary. Folded as a map from row id to the
      // turn that carried it, because the note itself is a *history row* — the fold's job is
      // only to say which of them the model has seen, and the transcript renders the text.
      // A frame whose payload cannot be read is counted as ignored rather than dropped: the
      // alternative is a note that silently stays "queued" forever.
      const steered = steeredPayload(payload);
      if (steered.message_ids.length === 0) {
        return { ...base, ignored: counted(run, event) };
      }
      const notes = { ...base.steers };
      for (const id of steered.message_ids) notes[id] = steered.turn;
      return { ...base, steers: notes };
    }
    case "tool_call.started": {
      const bubbles = ensureBubble(base.bubbles, event);
      const open = lastOpen(bubbles);
      if (open === null) return base;
      const started = startedPayload(payload);
      const index =
        payload["index"] === undefined ? open.toolCalls.length : started.index;
      const known = open.toolCalls.find((c) => c.index === index);
      return {
        ...base,
        bubbles: patch(bubbles, open.key, (bubble) => ({
          ...bubble,
          // One card per index. A *second* `started` for the same index is not a
          // duplicate the fold should drop: a gateway may open a slot with an argument
          // fragment and send the id and name afterwards, and the loop then re-announces
          // the identity as it arrives. Merging fills the card in instead of leaving it
          // anonymous, and never resurrects a field an earlier frame already carried.
          toolCalls: known
            ? bubble.toolCalls.map((c) =>
                c.index === index
                  ? {
                      ...c,
                      callId: c.callId ?? started.call_id,
                      name: c.name ?? started.name,
                    }
                  : c,
              )
            : [
                ...bubble.toolCalls,
                {
                  index,
                  callId: started.call_id,
                  name: started.name,
                  args: "",
                  status: "streaming",
                  resultChars: null,
                  code: null,
                  preview: null,
                  artifactId: null,
                } satisfies ToolCallUi,
              ],
        })),
      };
    }
    case "tool_call.args_delta": {
      const delta = argsDeltaPayload(payload);
      const index = payload["index"] === undefined ? null : delta.index;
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
                c.index === index ? { ...c, args: c.args + delta.delta } : c,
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
                  args: delta.delta,
                  status: "streaming",
                  resultChars: null,
                  code: null,
                  preview: null,
                  artifactId: null,
                } satisfies ToolCallUi,
              ],
        })),
      };
    }
    case "tool_call.completed":
    case "tool_call.failed": {
      const kind =
        event.type === "tool_call.completed" ? "completed" : "failed";
      const outcome = outcomePayload(payload, kind);
      const bubbles = base.bubbles;
      // The frame's own `status`, not its type: there is no `tool_call.denied` event, so
      // a denial arrives as `tool_call.failed` with `status: "denied"`, and folding on
      // the type alone would render "a rule stopped this" as "this broke".
      const status = kind === "completed" ? "completed" : outcome.status;
      return {
        ...base,
        bubbles: bubbles.map((bubble) => ({
          ...bubble,
          toolCalls: bubble.toolCalls.map((card) =>
            // Addressed by call id, which the outcome always carries. A card that never
            // learned its own (a stream resumed past the `started` frame, rule 3) cannot be
            // matched and stays `streaming` — inventing a positional match instead would
            // let one call's result land on a sibling's card, and a wrong answer shown as
            // a different tool's answer is worse than an unfinished one.
            card.callId !== null && card.callId === outcome.call_id
              ? {
                  ...card,
                  status,
                  resultChars: outcome.chars,
                  name: card.name ?? (outcome.name || null),
                  code: outcome.code,
                  preview: outcome.preview,
                  artifactId: outcome.artifact_id,
                }
              : card,
          ),
        })),
      };
    }
    case "interrupt.raised":
    case "interrupt.resolved": {
      // Both frames are addressed by `interrupt_id`, and both are folded — not rendered:
      // the card's content comes from the queue read, and this map is only "is this run
      // parked, and on what". A frame without an id is nothing the fold can act on, so it
      // leaves the run untouched rather than inventing a key (the row is durable either
      // way, and the next queue read will show it).
      const id = asString(payload, "interrupt_id");
      if (id === null) return base;
      if (event.type === "interrupt.raised") {
        return {
          ...base,
          interrupts: {
            ...base.interrupts,
            [id]: {
              id,
              type: asInterruptType(payload),
              // `raised` means pending; there is no other reading, and the server writes
              // the frame only for a row it just created in that state.
              status: "pending",
            },
          },
        };
      }
      const status = asInterruptStatus(payload);
      const known = base.interrupts[id];
      return {
        ...base,
        interrupts: {
          ...base.interrupts,
          [id]: {
            id,
            type: known?.type ?? null,
            // A `resolved` frame whose status this build cannot name still ends the wait:
            // "not pending" is the fact the panel needs, and `resolved` is the frame's own
            // name for it (T8.1: expiry and cancellation borrow this event's `status`).
            status: status ?? "resolved",
          },
        },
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
      // Rule 2's second half (T10.4a): a tool call is closed by its own outcome frame,
      // and a *lost* outcome would otherwise leave the card reading "running" on a run
      // that is over. The terminal's own type says which sentence to close it with:
      // a finished run answered its calls (the history refetch will pair them), a
      // cancelled one stopped them, a failed one broke them. Scoped to this run by
      // construction — a child's terminal frame lands on the child's RunUi, never here.
      return {
        ...base,
        status: terminal.status,
        terminal,
        bubbles: settleOpenToolCalls(bubbles, openCallStatus(event.type)),
      };
    }
    case "subagent.started": {
      // The parent's own frame about a child (T10.3): a delegation opened. Recorded rather
      // than rendered here — the card is the `task` tool call's, and this is the boundary that
      // tells a reader (or T10.4's tree) which run to hang under it.
      const started = delegationStarted(payload);
      if (started.run_id === null)
        return { ...base, ignored: counted(run, event) };
      return {
        ...base,
        delegations: {
          ...base.delegations,
          [started.run_id]: {
            runId: started.run_id,
            agent: started.agent ?? "subagent",
            callId: started.call_id,
            depth: started.depth ?? 1,
            status: "running",
            code: null,
          },
        },
      };
    }
    case "subagent.finished": {
      const finished = delegationFinished(payload);
      if (finished.run_id === null)
        return { ...base, ignored: counted(run, event) };
      const prior = base.delegations[finished.run_id];
      return {
        ...base,
        delegations: {
          ...base.delegations,
          [finished.run_id]: {
            // A finished frame for a delegation whose started frame this fold never saw (a
            // stream joined mid-run, or a started write that failed) still closes something:
            // built from what this frame carries, with the child id as its only claim, and an
            // unreadable `status` landing as `failed` rather than as a guess about the ending.
            runId: finished.run_id,
            agent: finished.agent ?? prior?.agent ?? "subagent",
            callId: prior?.callId ?? null,
            depth: prior?.depth ?? 1,
            status: finished.status ?? prior?.status ?? "failed",
            code: finished.code ?? prior?.code ?? null,
          },
        },
      };
    }
    case "heartbeat": {
      // §7's durable heartbeat, if a deployment ever writes one: liveness only.
      return base;
    }
    default: {
      // M6+ vocabulary (hooks, context.*), or a type added after this build. Counted, not
      // rendered, and never fatal — a stream that carries a frame the panel does not know
      // must still show the answer.
      return { ...base, ignored: counted(run, event) };
    }
  }
}

/** `subagent.started`, narrowed against the generated payload (T10.3). `run_id` is the one
 *  field the fold cannot do without, so it survives as nullable and the caller refuses the
 *  absent case — the same stance `outcomePayload` takes for a call id. */
function delegationStarted(payload: Payload): {
  run_id: string | null;
  agent: string | null;
  call_id: string | null;
  depth: number | null;
} {
  return {
    run_id: asString(payload, "run_id"),
    agent: asString(payload, "agent"),
    call_id: asString(payload, "call_id"),
    depth: asNumber(payload, "depth"),
  };
}

/** `subagent.finished`, narrowed. `status` is read through {@link DelegationStatus} rather
 *  than trusted: a frame from a newer build that added an ending must not be folded into one
 *  of the four this client knows. */
function delegationFinished(payload: Payload): {
  run_id: string | null;
  agent: string | null;
  status: DelegationStatus | null;
  code: string | null;
} {
  const value = payload["status"];
  return {
    run_id: asString(payload, "run_id"),
    agent: asString(payload, "agent"),
    status:
      value === "completed" ||
      value === "failed" ||
      value === "cancelled" ||
      value === "timeout"
        ? value
        : null,
    code: asString(payload, "code"),
  };
}

/** A frame this fold counts but does not model (§12's "UI 丢字" discipline: an ignored
 *  frame is still evidence, and `run.ignored` is where a later reader finds it). */
function counted(run: RunUi, event: Event): Record<string, number> {
  return { ...run.ignored, [event.type]: (run.ignored[event.type] ?? 0) + 1 };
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

/** What a still-`streaming` tool card becomes when this run's terminal frame lands
 *  (rule 2's second half above). `denied` is unreachable here on purpose: a denial has
 *  an outcome frame (`tool_call.failed{status:"denied"}`), so a card that never saw one
 *  was not denied — it was orphaned by a lost frame. */
function openCallStatus(type: EventType): ToolCallUi["status"] {
  if (type === "run.finished") return "completed";
  if (type === "run.cancelled") return "cancelled";
  return "failed";
}

function settleOpenToolCalls(
  bubbles: BubbleUi[],
  status: ToolCallUi["status"],
): BubbleUi[] {
  return bubbles.map((bubble) =>
    bubble.toolCalls.some((call) => call.status === "streaming")
      ? {
          ...bubble,
          toolCalls: bubble.toolCalls.map((call) =>
            call.status === "streaming" ? { ...call, status } : call,
          ),
        }
      : bubble,
  );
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

/** Runs in the order their first frame arrived — what the transcript renders.
 *
 *  Root runs only (T10.3): a subagent's run is in the fold but not in the conversation, which
 *  is the same split the backend draws for the model's own history. */
export function runs(state: ChatUiState): RunUi[] {
  return state.order.map((runId) => state.runs[runId]);
}

/** Every run the fold holds, delegated ones included, in first-frame order (T10.3).
 *
 *  Not the transcript — the *join*. A subagent's approval belongs to the same thread and the
 *  same user as its parent's, so the tray must consider the child's waits this thread's own,
 *  and `endedRuns` must be able to say "that card's run is over" about a child. Insertion order
 *  of the record is what makes this stable enough to memoise on: `state.runs` is only ever
 *  built by spreading an existing map, so a run enters at its first frame. */
export function foldedRuns(state: ChatUiState): RunUi[] {
  return Object.values(state.runs);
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

/** The waits this run announced that its stream has not seen end. */
export function waitingInterrupts(run: RunUi): InterruptUi[] {
  return Object.values(run.interrupts).filter(
    (entry) => entry.status === "pending",
  );
}

/** True while this run is parked on a human. `run.status` is not the source: §7 keeps
 *  `run.status` frames internal (only `run.started` and the terminal frame reach the UI
 *  stream), so `awaiting_input` is often exactly the status a live panel cannot see. */
export function isRunWaiting(run: RunUi): boolean {
  return waitingInterrupts(run).length > 0;
}

/** Whose turn it is, across every run on screen: what the composer says instead of a
 *  spinner. `null` means nothing in this fold is parked. */
export function waitingKind(runs: RunUi[]): InterruptUi["type"] | null {
  for (const run of runs) {
    for (const wait of waitingInterrupts(run)) {
      return wait.type;
    }
  }
  return null;
}
