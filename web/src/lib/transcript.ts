/**
 * Messages + live fold → transcript cards (T6.9, subagent nesting by T10.4a).
 *
 * Pure layer, same reason `reduce.ts` is pure: the rules below are the ones the panel
 * cannot be tested against without a DOM, and this repo renders through
 * `react-dom/server` in a node environment (no jsdom). So `reduce.ts` folds events into
 * bubbles, this file folds rows and bubbles into *what one user input produced*, and
 * `components/MessageRow.tsx` only turns that into markup.
 *
 * Four rules, each one the fix for something the flat list got wrong:
 *
 * 1. **A tool call is one card, start to finish.** The stream already folded that way
 *    (`reduce.ts` matches `tool_call.completed|failed` onto its card by `call_id`), but
 *    history does not: the loop persists the call as a `tool_call` part on the assistant
 *    row (`app/agent/loop.py`'s `_persist_assistant`) and the answer as a **separate
 *    `role='tool'` row** (`_persist_tool_result`), so a joined pair rendered as two rows —
 *    and the transcript visibly re-flowed at the terminal-frame refetch. Joining here, on
 *    `tool_call.payload.id` ↔ `tool_result.payload.call_id`, makes the live card and the
 *    history card the same card, which is what `MessageRow.tsx`'s header has always claimed
 *    was the goal ("the *stream* is the interesting case and history the boring one").
 * 2. **One user input is one card.** A run *is* one user send, and every assistant/tool row
 *    of a multi-turn tool loop carries that `run_id`, so consecutive rows sharing a run
 *    merge into one card holding thinking, intermediate text, tool calls, and the answer.
 * 3. **A user row always breaks a card** — even though `app/agent/assembly.py` stamps the
 *    user message with the *same* `run_id` as the run it triggered. Grouping on `run_id`
 *    alone would swallow the reader's own bubble into the answer it prompted.
 * 4. **A delegated run's rows belong inside its parent's `task` card, never at top
 *    level** (T10.4a). `GET /threads/{id}/messages` is the record face: it returns child
 *    runs' rows too, and their thread-level `seq` lands *between* the parent's task-call
 *    row and that call's own tool row — so rules 1–2 alone split the parent card in two
 *    and orphan the task call from its result (the bug this rule fixes: "task never
 *    finishes, transcript breaks in three"). The lineage is built from the durable record
 *    only: the parent's `role='tool'` row for a `task` call starts with the header line
 *    `app/tools/builtin/task.py::_facts` writes (`# subagent <name> (…, run=<child_id>) —
 *    …`), which names the child run id, plus `MessageView.run_id` on the child's own rows.
 *    The live fold (`subagent.*` frames) only adds *freshness* while the tool row does not
 *    exist yet — event rows are subject to T13.5's retention trim, so they are never the
 *    cold-load source. A grandchild joins the same way through its parent's (the child's)
 *    tool rows; live, a grandchild's *frames* never reach the root stream (single-hop
 *    `source_run_id` join, `app/agent/forward.py`), so depth-2 content appears once rows
 *    are persisted — a stated limit, not a gap to paper over.
 *
 * Ordering is unchanged from the flat list: persisted rows by `seq`, then the live
 * leftovers, which is chronological because an unpersisted bubble necessarily belongs to
 * the newest run. Dedupe by `message_id` is also unchanged — a `message.completed` frame
 * reports the row id the loop wrote, so "already on screen" stays an exact test.
 */

import { isRunOver } from "@/lib/reduce";
import type { BubbleUi, DelegationUi, RunUi } from "@/lib/reduce";
import {
  CHAT_TIME_GAP_MS,
  formatChatTime,
  stampFromIso,
  stripTimeSuffix,
} from "@/lib/time";
import type { ChatStamp } from "@/lib/time";
import type { MessagePartView, MessageView } from "@/types/generated/api";

/** The states a tool card can show. `streaming` is the fold's own state (no terminal
 *  frame yet); the rest are the wire's `tool_call.*` payload `status`, which is why
 *  `denied` and `cancelled` are separate from `failed` rather than collapsed into it: a
 *  rule that stopped a call and a call that broke are different things to tell a user,
 *  and both arrive on the same event type. */
export type ToolState =
  "streaming" | "completed" | "failed" | "denied" | "cancelled";

export interface RenderedTool {
  /** The provider's call id, or `null` when the frame/row never carried one. This is the
   *  join key a `tool_result` is matched with, and the only thing that makes rule 1
   *  possible — a positional match would let one call's answer land on a sibling's card. */
  id: string | null;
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
   *  without reading prose. History stores no code, so a reloaded card loses it: that is
   *  the persisted payload's limit (T6.8), not a gap in this fold. */
  code: string | null;
  /** Set on a `task` call whose delegation this panel can place (T10.4a): the subagent's
   *  own process, rendered one level deeper inside this card. Absent = not a delegation,
   *  or a child this transcript cannot attribute (then its rows stay top-level — a wrong
   *  nesting would be worse than an unfiled one). */
  sub?: SubTrace;
}

/** A delegation's ending, as the transcript shows it. Wider than {@link ToolState}
 *  because a subagent has outcomes a tool call does not (`timeout` is the parent giving
 *  up on the child; `running` persists while the brief is being worked). Sources agree
 *  on these five words: `SubagentFinishedPayload.status` on the stream, the header
 *  sentence of `render_task_report` in the rows. */
export type SubState =
  "running" | "completed" | "failed" | "cancelled" | "timeout";

/** The child run folded for display under its parent's `task` card (rule 4). */
export interface SubTrace {
  /** The `config/agents/<name>.md` name, as a label — never a lookup. */
  agent: string;
  state: SubState;
  /** True while the child may still produce frames; what keeps the block open. */
  streaming: boolean;
  /** The header's `turns=`/`tokens=` facts when the tool row exists, `null` live. */
  turnCount: number | null;
  totalTokens: number | null;
  /** The child's turns, through the same card machinery as the parent's (recursive: a
   *  grandchild nests under a `task` tool inside these turns). */
  process: RenderedTurn[];
  /** The child run's own outcome sentence when its terminal frame carried one
   *  ("failed: provider_error") — the card-level note, one line. */
  note: string | null;
}

/** One assistant message — one model turn — as the transcript shows it. */
export interface RenderedTurn {
  /** `message.id` once the row exists, else the bubble's `${run_id}:${seq}`: a key that
   *  survives the terminal-frame refetch, so a turn that was live and is now persisted
   *  updates in place instead of remounting (which would reset its `<details>`). */
  key: string;
  /** 1-based position among the card's turns, not the loop's `turn` counter: history has
   *  no turn column, and a positional label reads the same live and after a reload. */
  turn: number;
  thinking: string;
  text: string;
  tools: RenderedTool[];
  streaming: boolean;
  /** A turn-level state word: "interrupted (provider_error)", "partial view since reload". */
  note: string | null;
}

/** One attachment of a user row (T14.8). The payload keys are §6's
 *  `{attachment_id, name, media_type, size, workdir_path}`; like every read
 *  here the fields are narrowed, not asserted — a row from an older build
 *  renders as a nameless chip rather than throwing. `isImage` follows the
 *  *stored* media_type (the server's sniffed label, T14.3), not the part
 *  type alone: an image part whose bytes failed to read still says image,
 *  and the thumbnail endpoint 404s honestly. */
export interface RenderedAttachment {
  attachmentId: string | null;
  name: string;
  mediaType: string | null;
  size: number | null;
  isImage: boolean;
}

export interface PlainItem {
  kind: "plain";
  key: string;
  role: "user" | "system";
  text: string;
  /** Attachments of this row, in part order (the user's stated order — the
   *  same list the model's manifest names). Empty for system rows and for
   *  live bubbles: a bubble's row is refetched the moment it lands (§7's
   *  "history is rows"), so the persisted read is the only author. */
  attachments: RenderedAttachment[];
  streaming: boolean;
  note: string | null;
  /** The run this note was steered into, and the row's own run id when the row is a
   *  steering note (T8.6). `null` for an ordinary turn — the marker is in the row's part
   *  payload, which is the only place the service records that a user row interrupted a run.
   *  The renderer needs it because the row's *position* is not the fact: "this arrived while
   *  the agent was mid-task, and here is whether it was read" is. */
  steerOfRun: string | null;
  /** The instant the service stamped this user row with — its text suffix's line when
   *  there is one (every row written after the time moved out of the system prompt),
   *  the row's `created_at` otherwise. `null` only when neither parses, and for
   *  system rows. */
  stamp: ChatStamp | null;
  /** The one-line timestamp rendered above the bubble, decided by the list pass in
   *  {@link buildTranscript}: `null` when there is no stamp or when this row sits
   *  within {@link CHAT_TIME_GAP_MS} of the previous user row. */
  timeLabel: string | null;
}

/** One card: everything a single user input produced. */
export interface TurnItem {
  kind: "turns";
  key: string;
  runId: string | null;
  turns: RenderedTurn[];
  streaming: boolean;
  /** The run's outcome, stated once per card: "cancelled", "failed: provider_error". */
  note: string | null;
  /** Delegations of this card's run whose parent `task` call is not on screen (the call
   *  row is above the loaded page, or its `subagent.started` frame never landed). They
   *  render at the card's tail rather than being dropped or mis-attached (rule 4's last
   *  tier); the normal case nests inside the matching tool's {@link RenderedTool.sub}. */
  subs?: SubTrace[];
}

export type TranscriptItem = PlainItem | TurnItem;

// —— reading one row / one bubble ——————————————————————————————————————————————

/** A result that has not yet found the call it answers. */
interface PendingResult {
  callId: string | null;
  name: string | null;
  content: string | null;
  ok: boolean | null;
}

/** One assistant row or bubble, plus the results found in the same place. */
interface TurnEntry {
  groupKey: string;
  runId: string | null;
  turn: RenderedTurn;
  results: PendingResult[];
}

/** The units the card pass consumes, in transcript order. */
type RawEntry =
  | { kind: "plain"; item: PlainItem }
  | { kind: "turn"; entry: TurnEntry }
  | {
      kind: "results";
      groupKey: string;
      runId: string | null;
      results: PendingResult[];
    };

function stringField(
  payload: MessagePartView["payload"],
  key: string,
): string | null {
  return typeof payload[key] === "string" ? (payload[key] as string) : null;
}

/**
 * Read a row's parts into text, thinking, call cards, and unclaimed results.
 *
 * `payload` is `Record<string, unknown>` at the wire level (T5.3 left it open because the
 * producers emit plain dicts), so every read here narrows rather than asserts. The keys
 * are the ones `app/agent/loop.py` writes: `{text}` for text/thinking, `{id, name,
 * arguments}` for a call, `{call_id, name, content, ok}` for a result.
 */
function readParts(parts: MessagePartView[]): {
  thinking: string;
  text: string;
  tools: RenderedTool[];
  results: PendingResult[];
  attachments: RenderedAttachment[];
} {
  const text: string[] = [];
  const thinking: string[] = [];
  const tools: RenderedTool[] = [];
  const results: PendingResult[] = [];
  const attachments: RenderedAttachment[] = [];

  for (const part of parts) {
    const payload = part.payload;
    switch (part.type) {
      case "text": {
        const value = stringField(payload, "text");
        if (value !== null) text.push(value);
        continue;
      }
      case "thinking": {
        const value = stringField(payload, "text");
        if (value !== null) thinking.push(value);
        continue;
      }
      case "tool_call": {
        tools.push({
          id: stringField(payload, "id"),
          label: stringField(payload, "name") ?? "tool",
          // History has no "in flight" state: a row exists, so the call ended. What it
          // ended *as* comes from the matching `tool_result`, and until then "completed"
          // is the honest default for a row the run managed to persist.
          state: "completed",
          args: stringField(payload, "arguments"),
          result: null,
          chars: null,
          code: null,
        });
        continue;
      }
      case "tool_result": {
        const ok = payload["ok"];
        results.push({
          callId: stringField(payload, "call_id"),
          name: stringField(payload, "name"),
          content: stringField(payload, "content"),
          ok: typeof ok === "boolean" ? ok : null,
        });
        continue;
      }
      case "image":
      case "file": {
        // T14.8: the M14 rows this branch once deferred. The payload is §6's
        // attachment reference; every field is narrowed because a row written
        // by a future build must render as a leaner chip, not as `undefined`.
        const size = payload["size"];
        const mediaType = stringField(payload, "media_type");
        attachments.push({
          attachmentId: stringField(payload, "attachment_id"),
          name: stringField(payload, "name") ?? "attachment",
          mediaType,
          size: typeof size === "number" && Number.isFinite(size) ? size : null,
          isImage:
            part.type === "image" || (mediaType ?? "").startsWith("image/"),
        });
        continue;
      }
      default:
        // An unknown part type is a row from a newer build: ignoring it beats
        // rendering `undefined` (the rule this switch has always had).
        continue;
    }
  }
  return {
    thinking: thinking.join("\n"),
    text: text.join(""),
    tools,
    results,
    attachments,
  };
}

/** Is this row a steering note, and of which run? (`app/db/messages.py`'s label.) */
function steerOf(message: MessageView): boolean {
  return (
    message.role === "user" &&
    message.run_id !== null &&
    message.parts.some(
      (part) =>
        part.type === "text" && stringField(part.payload, "kind") === "steer",
    )
  );
}

function entryFromHistory(message: MessageView): RawEntry | null {
  const groupKey =
    message.run_id === null ? `msg:${message.id}` : `run:${message.run_id}`;
  const parsed = readParts(message.parts);

  if (message.role === "user" || message.role === "system") {
    // A user row's stored text ends with the wall-clock line the assembly wrote
    // (`format_time_suffix`); the bubble shows the user's words and the list pass
    // turns the instant into a centered timestamp above it. A system row is not
    // the reader's own message — its text is shown exactly as stored.
    const timed = message.role === "user" ? stripTimeSuffix(parsed.text) : null;
    return {
      kind: "plain",
      item: {
        kind: "plain",
        key: message.id,
        role: message.role,
        text: timed === null ? parsed.text : timed.text,
        attachments: parsed.attachments,
        streaming: false,
        note: null,
        steerOfRun: steerOf(message) ? message.run_id : null,
        stamp:
          timed === null
            ? null
            : (timed.stamp ?? stampFromIso(message.created_at)),
        timeLabel: null,
      },
    };
  }

  if (message.role === "tool") {
    // Never its own card (rule 1): the row exists to fill a call card the grouping pass has
    // already seen, or — when that call is not on screen — to be attached to the turn that
    // opened it.
    return parsed.results.length === 0
      ? null
      : {
          kind: "results",
          groupKey,
          runId: message.run_id,
          results: parsed.results,
        };
  }

  return {
    kind: "turn",
    entry: {
      groupKey,
      runId: message.run_id,
      turn: {
        key: message.id,
        turn: 0,
        thinking: parsed.thinking,
        text: parsed.text,
        tools: parsed.tools,
        streaming: false,
        note: null,
      },
      results: parsed.results,
    },
  };
}

/** Why this *turn* was cut short or is only partly ours, stated on the turn itself. */
function turnNote(bubble: BubbleUi): string | null {
  if (bubble.status === "aborted") {
    return `interrupted (${bubble.abortedReason ?? "interrupted"})`;
  }
  // Reducer rule 3's shape: a bubble opened by a delta above our resume cursor has no
  // turn/model, so what is on screen is a prefix of the answer.
  return bubble.implicit ? "partial view since reload" : null;
}

function entryFromBubble(run: RunUi, bubble: BubbleUi): TurnEntry {
  return {
    groupKey: `run:${run.runId}`,
    runId: run.runId,
    turn: {
      key: bubble.messageId ?? bubble.key,
      turn: 0,
      thinking: bubble.thinking,
      text: bubble.text,
      // The fold already joined each call with its result, so a live card needs no pairing
      // pass — which is exactly why rule 1 is a history-side fix.
      tools: bubble.toolCalls.map((call) => ({
        id: call.callId,
        label: call.name ?? "tool",
        state: call.status,
        args: call.args === "" ? null : call.args,
        result: call.preview,
        chars: call.resultChars,
        code: call.code,
      })),
      streaming: bubble.status === "open",
      note: turnNote(bubble),
    },
    results: [],
  };
}

// —— the card-level outcome ——————————————————————————————————————————————————

/**
 * The run's own outcome, which belongs to the card and not to any turn.
 *
 * A multi-turn run that stopped mid-way has three complete answers and one outcome, and
 * repeating the outcome under each reads like three failures — hence one line in the card
 * header. A turn-level note wins when it exists: "interrupted (provider_error)" already
 * says the same thing more precisely.
 */
function runOutcome(run: RunUi | undefined): string | null {
  if (
    run === undefined ||
    run.terminal === null ||
    run.status === "completed"
  ) {
    return null;
  }
  const code = run.error?.code ?? run.terminal.errorCode ?? "";
  // "cancelled" rather than "cancelled: cancelled" — the code repeats the status whenever
  // the cancellation was requested rather than caused, and saying it twice is noise.
  return code === "" || code === run.status
    ? run.status
    : `${run.status}: ${code}`;
}

// —— grouping ————————————————————————————————————————————————————————————————

/** A card under construction. `kind` exists so the final `map` narrows without a cast. */
interface GroupAccum {
  kind: "group";
  /** The run (or row) this card was opened for, before disambiguation. */
  base: string;
  key: string;
  runId: string | null;
  turns: RenderedTurn[];
  /** Results still unmatched, with the index of the turn that opened them (the last turn
   *  seen so far, or `-1` when no turn of this run is on screen at all). */
  orphans: { at: number; result: PendingResult }[];
}

function orphanCard(result: PendingResult): RenderedTool {
  return {
    id: result.callId,
    label: result.name ?? "tool",
    state: result.ok === false ? "failed" : "completed",
    args: null,
    result: result.content,
    chars: result.content === null ? null : result.content.length,
    code: null,
  };
}

/** Pair each pending result with its call, then place what is left over. */
function pairTools(
  groupKey: string,
  turns: RenderedTurn[],
  orphans: GroupAccum["orphans"],
): void {
  const byId = new Map<string, RenderedTool>();
  for (const turn of turns) {
    for (const tool of turn.tools) {
      if (tool.id !== null && !byId.has(tool.id)) byId.set(tool.id, tool);
    }
  }

  const pending = orphans.splice(0, orphans.length);
  const unmatched: GroupAccum["orphans"] = [];
  for (const orphan of pending) {
    const tool =
      orphan.result.callId === null
        ? undefined
        : byId.get(orphan.result.callId);
    if (tool === undefined) {
      unmatched.push(orphan);
      continue;
    }
    // The call card keeps its identity (name, args) and gains the answer. `ok` is the only
    // status history stores; the failure `code` lives on the event, not the row (T6.8).
    tool.result = orphan.result.content;
    tool.chars =
      orphan.result.content === null ? null : orphan.result.content.length;
    if (orphan.result.ok !== null) {
      tool.state = orphan.result.ok ? "completed" : "failed";
    }
    if (tool.label === "tool") tool.label = orphan.result.name ?? "tool";
  }

  // An answer whose call never arrived: the history page is a prefix (`HISTORY_PAGES`), or
  // `repair_history` wrote the answer behind the message that opened it and that message is
  // not ours to read. It still goes on screen — dropped, it would be a tool result the
  // model saw and the user never did.
  let headless: RenderedTurn | null = null;
  for (const orphan of unmatched) {
    const target = orphan.at >= 0 ? turns[orphan.at] : undefined;
    if (target === undefined) {
      if (headless === null) {
        headless = {
          // One holder per card: these turns have no message of their own, so the card's
          // key is what makes it addressable without inventing an id per result.
          key: `headless:${groupKey}`,
          turn: 0,
          thinking: "",
          text: "",
          tools: [],
          streaming: false,
          note: null,
        };
        turns.push(headless);
      }
      headless.tools.push(orphanCard(orphan.result));
    } else {
      target.tools.push(orphanCard(orphan.result));
    }
  }
}

function finishGroup(
  acc: GroupAccum,
  runById: Map<string, RunUi>,
  carriesOutcome: boolean,
): TurnItem {
  pairTools(acc.key, acc.turns, acc.orphans);
  const turns = acc.turns.map((turn, index) => ({ ...turn, turn: index + 1 }));
  const last = turns[turns.length - 1];
  return {
    kind: "turns",
    key: acc.key,
    runId: acc.runId,
    turns,
    streaming: turns.some((turn) => turn.streaming),
    note:
      carriesOutcome && (last === undefined || last.note === null)
        ? runOutcome(runById.get(acc.runId ?? ""))
        : null,
  };
}

/**
 * Everything the panel renders, in one list.
 *
 * `messages` is the persisted page (ascending by `seq`), `liveRuns` the fold in
 * first-frame order — the same two inputs `ChatPanel` already had, and the same
 * history-then-live order, now grouped instead of concatenated. `foldedRuns` (T10.4a)
 * is the fold *including* delegated runs: never rendered at top level, it names the
 * children that exist and supplies their content while their rows are not yet
 * persisted. Omitted = no nesting knowledge at all, which is what every pre-T10.4a
 * caller passes and why the parameter is optional. `now` (epoch ms) is the clock the
 * timestamp rules compare against — injected so a test never reads the wall clock.
 */
export function buildTranscript(
  messages: MessageView[],
  liveRuns: RunUi[],
  foldedRuns: RunUi[] = [],
  now: number = Date.now(),
): TranscriptItem[] {
  const persisted = new Set(messages.map((message) => message.id));
  const runById = new Map(liveRuns.map((run) => [run.runId, run]));
  const children = collectChildren(deriveSubagentLineage(messages), foldedRuns);

  const entries: RawEntry[] = [];
  for (const message of messages) {
    // Rule 4: a child run's rows live inside its parent's task card, so they must not
    // reach the top-level grouping at all — that interleave is what used to split one
    // run into `run:P` / `run:P#2` and orphan the task call from its tool row. The
    // `persisted` dedupe set above is built from the UNFILTERED list on purpose: a child
    // bubble that has since become a row must still fold away, row or no row.
    if (message.run_id !== null && children.has(message.run_id)) continue;
    const entry = entryFromHistory(message);
    if (entry !== null) entries.push(entry);
  }
  for (const run of liveRuns) {
    for (const bubble of run.bubbles) {
      // A bubble the loop has since persisted is on screen as a history row; showing both
      // would double the answer at the exact moment the terminal frame refetches.
      if (bubble.messageId !== null && persisted.has(bubble.messageId))
        continue;
      entries.push({ kind: "turn", entry: entryFromBubble(run, bubble) });
    }
  }

  const items = layoutEntries(entries);

  // The run's outcome belongs to the card that ended the run, not to each of its cards.
  const lastCardOfRun = new Map<string, string>();
  for (const item of items) {
    if (item.kind === "group" && item.runId !== null) {
      lastCardOfRun.set(item.runId, item.key);
    }
  }

  const ctx: NestingCtx = {
    messages,
    persisted,
    foldedById: new Map(foldedRuns.map((run) => [run.runId, run])),
    childrenByParent: groupChildrenByParent(children),
    visiting: new Set(),
  };
  return stampUserTimes(
    items.map((item) => {
      if (item.kind === "plain") return annotateSteer(item, runById);
      const card = finishGroup(
        item,
        runById,
        item.runId !== null && lastCardOfRun.get(item.runId) === item.key,
      );
      attachSubs(card, ctx);
      return card;
    }),
    now,
  );
}

/**
 * The centered timestamp above each user bubble (the display half of the
 * suffix the service writes). One pass because the rule reads the *previous*
 * user row: two adjacent user messages within {@link CHAT_TIME_GAP_MS} of each
 * other share one timestamp — the later row adds no information a reader needs
 * twice. The gap test is on absolute distance so a clock-skewed pair cannot
 * manufacture "more than five minutes ago".
 */
function stampUserTimes(
  items: TranscriptItem[],
  now: number,
): TranscriptItem[] {
  let prevUserMs: number | null = null;
  return items.map((item) => {
    if (item.kind !== "plain" || item.role !== "user") return item;
    const stamp = item.stamp;
    if (stamp === null) return { ...item, timeLabel: null };
    const close =
      prevUserMs !== null &&
      Math.abs(stamp.epochMs - prevUserMs) <= CHAT_TIME_GAP_MS;
    prevUserMs = stamp.epochMs;
    return {
      ...item,
      timeLabel: close ? null : formatChatTime(stamp, now),
    };
  });
}

// —— subagent nesting (T10.4a, rule 4) ——————————————————————————————————————————

/** One delegation as the transcript learned it, from either source (rows first, fold
 *  for freshness). `callId` is the join to the parent's `task` card; `null` = unknown,
 *  which lands the child at the card tail rather than on a guessed call. */
interface ChildRecord {
  childRunId: string;
  parentRunId: string;
  callId: string | null;
  agent: string;
  state: SubState;
  turnCount: number | null;
  totalTokens: number | null;
}

/** What the recursion needs: the same row list, the persisted ids, the fold lookup, the
 *  children per parent, and a visited guard so a malformed lineage cycle terminates. */
interface NestingCtx {
  messages: MessageView[];
  persisted: Set<string>;
  foldedById: Map<string, RunUi>;
  childrenByParent: Map<string, ChildRecord[]>;
  visiting: Set<string>;
}

/** `task` as the rows spell it — the name the permission engine, the tool registry, and
 *  `ToolSpec.name` all agree on (`app/tools/builtin/task.py`). */
const TASK_TOOL_NAME = "task";

/** `app/tools/builtin/task.py::_facts`'s first line: `# subagent <name> (k=v, …)`. The
 *  parser reads ONLY that line (plus a possible `<untrusted …>` prefix, today applied at
 *  render rather than persist — tolerated so a producer move cannot silently orphan the
 *  feature); the child's report body, which is untrusted model prose, is never scanned.
 *  The shape is pinned producer-side by `test_tools_task.py`. */
const SUB_HEADER_RE = /^# subagent (\S+)(?:\(([^)]*)\))?/;
const RUN_FIELD_RE = /\brun=([A-Za-z0-9_-]+)/;
const TURNS_FIELD_RE = /\bturns=(\d+)/;
const TOKENS_FIELD_RE = /\btokens=(\d+)/;

/** The line `_facts` wrote, or `null` if this content does not start like a delegation. */
function subHeaderLine(content: string): string | null {
  for (const raw of content.split("\n", 3)) {
    const line = raw.trim();
    if (line === "" || line.startsWith("<untrusted")) continue;
    return SUB_HEADER_RE.test(line) ? line : null;
  }
  return null;
}

/** The header's ending sentence. Order is the contract: the cancelled sentence also
 *  contains "completed" ("Treat the delegation as never having completed"), so the
 *  more specific words have to be tested first. `ok` is the row's own last resort —
 *  a header this parser cannot place a sentence on is still a finished delegation. */
function rowSubState(line: string, ok: boolean | null): SubState {
  if (line.includes("timed out")) return "timeout";
  if (line.includes("cancelled")) return "cancelled";
  if (line.includes("failed")) return "failed";
  if (line.includes("completed")) return "completed";
  return ok === false ? "failed" : "completed";
}

function intField(re: RegExp, text: string): number | null {
  const found = re.exec(text);
  return found === null ? null : Number(found[1]);
}

/** One row's tool_result payload, if it is a `task` answer carrying a run pointer.
 *
 *  The name gate is belt-and-braces in the direction the plan asked for: a *different*
 *  tool whose output happens to begin like the header must not claim a lineage. The name
 *  is read from the part itself (loop's `_persist_tool_result` writes `{call_id, name,
 *  content, ok}`), falling back to the `tool_call` part it answers; unresolvable name =
 *  not attributed, never guessed from content. */
function rowLineage(
  message: MessageView,
  part: MessagePartView,
  callNames: Map<string, string>,
): ChildRecord | null {
  if (message.run_id === null) return null;
  const callId = stringField(part.payload, "call_id");
  const name =
    stringField(part.payload, "name") ??
    (callId === null ? null : (callNames.get(callId) ?? null));
  if (name !== TASK_TOOL_NAME) return null;
  const content = stringField(part.payload, "content");
  if (content === null) return null;
  const head = subHeaderLine(content);
  if (head === null) return null;
  const run = RUN_FIELD_RE.exec(head);
  if (run === null) return null; // refused / no-child reports have no run to point at
  const ok = part.payload["ok"];
  return {
    childRunId: run[1],
    parentRunId: message.run_id,
    callId,
    agent: SUB_HEADER_RE.exec(head)?.[1] ?? "subagent",
    state: rowSubState(head, typeof ok === "boolean" ? ok : null),
    turnCount: intField(TURNS_FIELD_RE, head),
    totalTokens: intField(TOKENS_FIELD_RE, head),
  };
}

/**
 * The durable half of the join: scan the persisted rows. Nothing here reads events —
 * `event_log` will be retention-trimmed (T13.5), the message rows will not.
 */
export function deriveSubagentLineage(
  messages: MessageView[],
): Map<string, ChildRecord> {
  // `tool_call` parts index, so a result row whose payload lost `name` can still be
  // attributed by its call id (loop writes both, but this is the same pairing rule 1
  // already applies — one pairing logic, read from both ends).
  const callNames = new Map<string, string>();
  for (const message of messages) {
    if (message.role !== "assistant") continue;
    for (const part of message.parts) {
      if (part.type !== "tool_call") continue;
      const id = stringField(part.payload, "id");
      const name = stringField(part.payload, "name");
      if (id !== null && name !== null) callNames.set(id, name);
    }
  }
  const out = new Map<string, ChildRecord>();
  for (const message of messages) {
    if (message.role !== "tool") continue;
    for (const part of message.parts) {
      if (part.type !== "tool_result") continue;
      const lineage = rowLineage(message, part, callNames);
      // A later row for the same child overrides: tool answers are written once, so an
      // override can only come from `repair_history` re-landing the answer, and the
      // re-landed row is the one the reader has to agree with.
      if (lineage !== null) out.set(lineage.childRunId, lineage);
    }
  }
  return out;
}

/** A terminal run row's status, spoken in the delegation's vocabulary. */
function runStatusState(run: RunUi): SubState {
  if (run.status === "completed") return "completed";
  if (run.status === "cancelled") return "cancelled";
  return "failed";
}

/** What the fold has to say about a child's ending, or `null` when the row is the
 *  better witness (a `running` frame under an already-answered tool row is staleness,
 *  not news: the parent persisted its answer, the delegation is over). */
function foldState(
  status: DelegationUi["status"],
  childRun: RunUi | undefined,
  parentRun: RunUi | undefined,
  rowState: SubState | null,
): SubState {
  if (status !== "running") return status;
  if (childRun !== undefined && isRunOver(childRun))
    return runStatusState(childRun);
  if (rowState !== null) return rowState;
  // The parent is over and neither the finished frame nor the tool row arrived: the
  // delegation ended without the stream saying how — close it as the parent closed.
  if (parentRun !== undefined && isRunOver(parentRun))
    return runStatusState(parentRun);
  return "running";
}

/** Rows ∪ fold, keyed by child run id. The fold is scanned across *every* run's
 *  `delegations` (a child authors its own grandchildren's started/finished frames), so
 *  the map holds the whole visible subtree. */
function collectChildren(
  lineage: Map<string, ChildRecord>,
  foldedRuns: RunUi[],
): Map<string, ChildRecord> {
  const children = new Map<string, ChildRecord>(lineage);
  const byId = new Map(foldedRuns.map((run) => [run.runId, run]));
  for (const run of foldedRuns) {
    for (const d of Object.values(run.delegations)) {
      const prior = children.get(d.runId);
      if (prior === undefined) {
        children.set(d.runId, {
          childRunId: d.runId,
          parentRunId: run.runId,
          callId: d.callId,
          agent: d.agent,
          state: foldState(d.status, byId.get(d.runId), run, null),
          turnCount: null,
          totalTokens: null,
        });
        continue;
      }
      children.set(d.runId, {
        ...prior,
        // Rows outrank frames for identity (both name the same thing; the row is the
        // durable author), frames outrank rows for freshness of the ending.
        callId: prior.callId ?? d.callId,
        state: foldState(d.status, byId.get(d.runId), run, prior.state),
      });
    }
    // A child run whose frames joined the stream (source_run_id) but whose parent never
    // announced it (the started frame is best-effort): still a child — its rows must not
    // leak top-level. Call unknown ⇒ the card tail.
    if (run.parentRunId !== null && !children.has(run.runId)) {
      children.set(run.runId, {
        childRunId: run.runId,
        parentRunId: run.parentRunId,
        callId: null,
        agent: "subagent",
        state: isRunOver(run) ? runStatusState(run) : "running",
        turnCount: null,
        totalTokens: null,
      });
    }
  }
  return children;
}

function groupChildrenByParent(
  children: Map<string, ChildRecord>,
): Map<string, ChildRecord[]> {
  const byParent = new Map<string, ChildRecord[]>();
  for (const child of children.values()) {
    const list = byParent.get(child.parentRunId);
    if (list === undefined) byParent.set(child.parentRunId, [child]);
    else list.push(child);
  }
  return byParent;
}

/** The shared card layout: entries in transcript order → plain items and open groups,
 *  applying rules 2–3 (user rows break cards, runs merge). Used for the top level and,
 *  recursively, for each child run — one mechanism, not a special nesting pass. */
function layoutEntries(entries: RawEntry[]): (PlainItem | GroupAccum)[] {
  const items: (PlainItem | GroupAccum)[] = [];
  const bases = new Map<string, number>();
  let acc: GroupAccum | null = null;

  for (const entry of entries) {
    if (entry.kind === "plain") {
      // Rule 3: a user row closes the current card and stands alone.
      acc = null;
      items.push(entry.item);
      continue;
    }
    const groupKey =
      entry.kind === "turn" ? entry.entry.groupKey : entry.groupKey;
    const runId = entry.kind === "turn" ? entry.entry.runId : entry.runId;
    if (acc === null || acc.base !== groupKey) {
      // A card's key is also its React key, so it has to be unique even when one run is
      // split into cards — which is what a resumed run looks like, because §4's
      // `awaiting_input` reply is another user row inside the *same* run.
      // Annotated because un-annotated, TS infers this through the object literal below and
      // calls it circular (TS7022) — a quirk of the conditional key, not of this expression.
      const prior: number = bases.get(groupKey) ?? 0;
      bases.set(groupKey, prior + 1);
      acc = {
        kind: "group",
        base: groupKey,
        key: prior === 0 ? groupKey : `${groupKey}#${prior + 1}`,
        runId,
        turns: [],
        orphans: [],
      };
      items.push(acc);
    }
    if (entry.kind === "turn") {
      acc.turns.push(entry.entry.turn);
      for (const result of entry.entry.results) {
        acc.orphans.push({ at: acc.turns.length - 1, result });
      }
    } else {
      for (const result of entry.results) {
        acc.orphans.push({ at: acc.turns.length - 1, result });
      }
    }
  }
  return items;
}

/** Hang each of this card's children where it belongs: the tool card its parent `task`
 *  call names, else the card tail. Recurses through {@link buildSubTrace}. */
function attachSubs(card: TurnItem, ctx: NestingCtx): void {
  if (card.runId === null) return;
  const kids = ctx.childrenByParent.get(card.runId);
  if (kids === undefined) return;
  for (const kid of kids) {
    const trace = buildSubTrace(kid, ctx);
    if (trace === null) continue;
    const tool =
      kid.callId === null
        ? null
        : (card.turns
            .flatMap((turn) => turn.tools)
            .find((candidate) => candidate.id === kid.callId) ?? null);
    if (tool === null) {
      (card.subs ??= []).push(trace);
      continue;
    }
    tool.sub = trace;
    // A persisted assistant row has no "in flight" state, so `readParts` defaults its
    // tool_call parts to "completed". For a finished call that is honest (the tool row
    // confirms it via `ok`), but a `task` whose child is still running has an assistant
    // row well ahead of its answer row — the child runs for minutes between the two.
    // While the task's own result is not yet on screen, the live subtrace is the better
    // witness: it says "running", and the card must not claim "done" underneath it.
    if (tool.result === null) {
      if (trace.streaming) tool.state = "streaming";
      else if (trace.state === "cancelled") tool.state = "cancelled";
      else if (trace.state !== "completed") tool.state = "failed";
    }
  }
}

/** The child's own transcript, built with the same row→card pipeline (grandchildren
 *  included), or from the fold's bubbles while its rows are not persisted yet. */
function buildSubTrace(kid: ChildRecord, ctx: NestingCtx): SubTrace | null {
  if (ctx.visiting.has(kid.childRunId)) return null; // malformed lineage cycle
  ctx.visiting.add(kid.childRunId);

  const entries: RawEntry[] = [];
  for (const message of ctx.messages) {
    if (message.run_id !== kid.childRunId) continue;
    const entry = entryFromHistory(message);
    if (entry !== null) entries.push(entry);
  }
  const run = ctx.foldedById.get(kid.childRunId);
  if (run !== undefined) {
    for (const bubble of run.bubbles) {
      if (bubble.messageId !== null && ctx.persisted.has(bubble.messageId))
        continue;
      entries.push({ kind: "turn", entry: entryFromBubble(run, bubble) });
    }
  }

  // Children have no user rows (the brief lives in the parent's call args), so rule 3
  // never fires inside a subtrace; a plain item here would be a record anomaly, and the
  // honest reading is "not ours to place", same as the top level dropping it nowhere.
  const groups = layoutEntries(entries).filter(
    (item): item is GroupAccum => item.kind === "group",
  );
  const runById = new Map<string, RunUi>(
    run === undefined ? [] : [[run.runId, run]],
  );
  const cards = groups.map((group, index) =>
    // The outcome note belongs to the last card of the child, same rule as the parent.
    finishGroup(group, runById, index === groups.length - 1),
  );
  for (const card of cards) attachSubs(card, ctx);

  return {
    agent: kid.agent,
    state: kid.state,
    streaming: kid.state === "running",
    turnCount: kid.turnCount,
    totalTokens: kid.totalTokens,
    process: cards.flatMap((card) => card.turns),
    note: cards.length === 0 ? null : (cards[cards.length - 1].note ?? null),
  };
}

// —— steering notes (T8.6) —————————————————————————————————————————————————————————

/**
 * The sentence under a steering note, from the fold's read-state.
 *
 * Three states, and the third is the reason this is not just a badge:
 *
 * * `turn` — the loop said it put this row into turn *n*'s request (`message.steered`);
 * * `queued` — the run is still going, so the note waits for the next boundary;
 * * `unread` — the run is over and never reached a boundary after this row. That is not an
 *   error and not a lie to hide: the note is still in the thread, so the *next* run of this
 *   thread reads it as part of the history, which is what the sentence says it will do.
 *
 * `null` for a row that is not a note, so the caller can pass every plain item through here.
 */
export function steerNote(
  turn: number | undefined,
  runOver: boolean,
): string | null {
  if (turn !== undefined) {
    return turn === 1 ? "read at turn 1" : `read at turn ${turn}`;
  }
  return runOver
    ? "not read this run — it is in the thread for the next one"
    : "queued — read at the next turn";
}

/** Fill in the note sentence for steering rows. Content comes from the row (history is the
 *  one author of what was said); the fold only decides which of the three sentences is true. */
function annotateSteer(
  item: PlainItem,
  runById: Map<string, RunUi>,
): PlainItem {
  if (item.steerOfRun === null) return item;
  const run = runById.get(item.steerOfRun);
  if (run === undefined) {
    // A note whose run is not in this fold (an old thread reloaded, so no stream was ever
    // opened for it): the row is real and its role is legible from its position, so the
    // honest rendering is the label without a claim about the model having read it.
    return { ...item, note: "steering note" };
  }
  return {
    ...item,
    note: steerNote(run.steers[item.key], isRunOver(run)),
  };
}
