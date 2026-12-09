/**
 * Messages + live fold → transcript cards (T6.9).
 *
 * Pure layer, same reason `reduce.ts` is pure: the rules below are the ones the panel
 * cannot be tested against without a DOM, and this repo renders through
 * `react-dom/server` in a node environment (no jsdom). So `reduce.ts` folds events into
 * bubbles, this file folds rows and bubbles into *what one user input produced*, and
 * `components/MessageRow.tsx` only turns that into markup.
 *
 * Three rules, each one the fix for something the flat list got wrong:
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
 *
 * Ordering is unchanged from the flat list: persisted rows by `seq`, then the live
 * leftovers, which is chronological because an unpersisted bubble necessarily belongs to
 * the newest run. Dedupe by `message_id` is also unchanged — a `message.completed` frame
 * reports the row id the loop wrote, so "already on screen" stays an exact test.
 */

import { isRunOver } from "@/lib/reduce";
import type { BubbleUi, RunUi } from "@/lib/reduce";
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

export interface PlainItem {
  kind: "plain";
  key: string;
  role: "user" | "system";
  text: string;
  streaming: boolean;
  note: string | null;
  /** The run this note was steered into, and the row's own run id when the row is a
   *  steering note (T8.6). `null` for an ordinary turn — the marker is in the row's part
   *  payload, which is the only place the service records that a user row interrupted a run.
   *  The renderer needs it because the row's *position* is not the fact: "this arrived while
   *  the agent was mid-task, and here is whether it was read" is. */
  steerOfRun: string | null;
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
} {
  const text: string[] = [];
  const thinking: string[] = [];
  const tools: RenderedTool[] = [];
  const results: PendingResult[] = [];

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
      default:
        // image / file: attachments are rejected before M6 (§7's 422), so a row carrying
        // one is from a future milestone. Ignoring it beats rendering `undefined`.
        continue;
    }
  }
  return {
    thinking: thinking.join("\n"),
    text: text.join(""),
    tools,
    results,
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
    return {
      kind: "plain",
      item: {
        kind: "plain",
        key: message.id,
        role: message.role,
        text: parsed.text,
        streaming: false,
        note: null,
        steerOfRun: steerOf(message) ? message.run_id : null,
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
 * history-then-live order, now grouped instead of concatenated.
 */
export function buildTranscript(
  messages: MessageView[],
  liveRuns: RunUi[],
): TranscriptItem[] {
  const persisted = new Set(messages.map((message) => message.id));
  const runById = new Map(liveRuns.map((run) => [run.runId, run]));
  const entries: RawEntry[] = [];

  for (const message of messages) {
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

  // The run's outcome belongs to the card that ended the run, not to each of its cards.
  const lastCardOfRun = new Map<string, string>();
  for (const item of items) {
    if (item.kind === "group" && item.runId !== null) {
      lastCardOfRun.set(item.runId, item.key);
    }
  }

  return items.map((item) =>
    item.kind === "plain"
      ? annotateSteer(item, runById)
      : finishGroup(
          item,
          runById,
          item.runId !== null && lastCardOfRun.get(item.runId) === item.key,
        ),
  );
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
