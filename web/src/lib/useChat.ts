"use client";

/**
 * The chat panel's state machine (docs/plan.md T5.4's "聊天面板流式渲染").
 *
 * This is where the three layers meet, and the interesting part is what happens at their
 * seams:
 *
 * - **The transcript is history plus the live fold, deduped by message id.** A
 *   `message.completed` frame carries the id of the row the loop just wrote, and history
 *   rows carry the same id, so "already on screen" is an exact question rather than a
 *   heuristic. That matters because a run is *not* one message (multi-turn runs persist
 *   one row per turn) and because a cancelled run's partial answer has no row at all and
 *   must keep being rendered from the stream.
 * - **A refetch happens at the terminal frame, not on a timer.** §4's `_finish` writes the
 *   run row *before* it emits the terminal event, precisely so a client that reacts to the
 *   event by reading the API sees a consistent pair. Refetching earlier can miss the last
 *   assistant row; refetching on a timer is a race with a nicer name.
 * - **Reload reattaches.** §7's run lifecycle is decoupled from the request, so a page
 *   that comes back with `active_run` set opens the stream at `after=0` and replays the
 *   run's durable rows through the same reducer that watched it live. The reducer's
 *   `(run_id, seq)` dedupe is what makes that replay idempotent.
 *
 * Nothing here knows the service's address: `lib/api.ts` speaks `/api/v1/...` and the
 * proxy in `next.config.ts` carries it, which is what keeps the session cookie first-party.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  ApiFailure,
  cancelRun,
  createThread,
  getThread,
  listMessages,
  newClientMsgId,
  postMessage,
} from "@/lib/api";
import { emptyChat, isRunOver, reduce, runs } from "@/lib/reduce";
import type { ChatUiState, RunUi } from "@/lib/reduce";
import { openEventStream } from "@/lib/sse";
import type { EventStreamHandle, StreamStatus } from "@/lib/sse";
import type { MessageView, ThreadView } from "@/types/generated/api";

/** `app/api/messages.py`'s `MAX_PAGE` (500) mirrored deliberately: asking for more than the
 *  server's ceiling is a 422, and asking for its default (50) would turn an ordinary thread
 *  into ten round trips. */
const HISTORY_PAGE = 500;

/** The walk's cap: 20 pages is 10 000 rows, which no thread of this product's shape reaches
 *  in practice. It exists so a pathological thread cannot turn mounting the panel into an
 *  unbounded request loop. Reaching it is *reported* (`historyTruncated`), never presented as
 *  "the whole conversation" — and because §7 pages forward only, a capped walk holds the
 *  oldest rows, which is what the banner then says. Anchored/backward history paging is
 *  T5.5's thread work. */
const HISTORY_PAGES = 20;

/** Where the panel keeps its thread across a reload. sessionStorage, not localStorage:
 *  a thread is not a credential, and "this tab is looking at this conversation" should die
 *  with the tab rather than be shared with a second window showing a different user. */
const THREAD_KEY = "vanilla.thread";

export type PanelStatus =
  | "loading"
  | "ready"
  | "sending"
  | "streaming"
  | "reconnecting"
  | "cancelling"
  | "offline";

export interface ChatPanel {
  thread: ThreadView | null;
  /** Persisted rows (history), ascending by `seq`. */
  messages: MessageView[];
  /** True when `HISTORY_PAGES` was exhausted: what is on screen is a prefix, not the
   *  whole thread. Stated rather than inferred, because "the top is missing" must never
   *  look like "the conversation started here". */
  historyTruncated: boolean;
  /** The live fold, for what history does not contain yet. */
  liveRuns: RunUi[];
  status: PanelStatus;
  /** Stream transport state, kept separate from `status`: §7's 断开 ≠ 取消 means a dropped
   *  stream is not a stopped run, and the panel must be able to say exactly that. */
  stream: StreamStatus | "idle";
  error: string | null;
  send: (content: string) => Promise<void>;
  stop: () => Promise<void>;
  reset: () => void;
}

function readStoredThread(): string | null {
  if (typeof window === "undefined") return null;
  return window.sessionStorage.getItem(THREAD_KEY);
}

function writeStoredThread(threadId: string | null): void {
  if (typeof window === "undefined") return;
  if (threadId === null) window.sessionStorage.removeItem(THREAD_KEY);
  else window.sessionStorage.setItem(THREAD_KEY, threadId);
}

export function useChat(enabled: boolean): ChatPanel {
  const [thread, setThread] = useState<ThreadView | null>(null);
  const [messages, setMessages] = useState<MessageView[]>([]);
  const [historyTruncated, setHistoryTruncated] = useState(false);
  const [chat, setChat] = useState<ChatUiState>(emptyChat);
  const [stream, setStream] = useState<StreamStatus | "idle">("idle");
  const [sending, setSending] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const handle = useRef<EventStreamHandle | null>(null);
  /** Runs whose terminal frame already triggered the history refetch. Declared above its
   *  readers so neither the effect nor `reset` reaches for something defined later. */
  const settledRef = useRef<Set<string>>(new Set());

  /**
   * Load the whole persisted transcript.
   *
   * §7's `GET /threads/{id}/messages` pages *forward* by `seq` (`next_after_seq` is "ask
   * again from here"), so one page is the *oldest* rows — showing that and letting a live run
   * append below it would silently drop the recent conversation, which is the part the user
   * is looking for. Hence: walk the pages. `HISTORY_PAGES` caps the walk so a pathological
   * thread cannot make mounting the panel an unbounded request loop; hitting the cap is
   * reported in state rather than passed off as the whole history.
   */
  const refreshMessages = useCallback(
    async (threadId: string): Promise<void> => {
      const collected: MessageView[] = [];
      let after = 0;
      let complete = false;
      for (let page = 0; page < HISTORY_PAGES; page += 1) {
        const result = await listMessages(threadId, {
          after_seq: after,
          limit: HISTORY_PAGE,
        });
        collected.push(...result.messages);
        if (result.next_after_seq === null) {
          complete = true;
          break;
        }
        after = result.next_after_seq;
      }
      setMessages(collected);
      setHistoryTruncated(!complete);
    },
    [],
  );

  /** Open (or re-open) the stream for one run. Idempotent by the reducer's dedupe, so
   *  calling this twice for the same run is allowed and costs a replay. */
  const attach = useCallback((threadId: string, runId: string) => {
    handle.current?.close();
    const next = openEventStream({
      threadId,
      runId,
      after: 0,
      onEvent: (event) => {
        setChat((state) => reduce(state, event));
      },
      onStatus: (status) => {
        setStream(status);
      },
      onProtocolIssue: (issue) => {
        // A frame that is not an envelope is a contract break, and the only place it
        // can be surfaced is here — the row is durable, so a reconnect will not fix it.
        setError(`unrecognised event on the stream (${issue.reason})`);
      },
    });
    handle.current = next;
  }, []);

  // Boot: restore the thread, load its history, and reattach to whatever is still running.
  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    const threadId = readStoredThread();
    if (threadId === null) return;
    (async () => {
      try {
        const detail = await getThread(threadId);
        if (cancelled) return;
        setThread(detail);
        await refreshMessages(detail.id);
        if (cancelled) return;
        // `active_run` is the row-level truth (§7's detail response carries it exactly so
        // a client does not have to guess from a stream it has not opened yet).
        if (detail.active_run !== null) attach(detail.id, detail.active_run.id);
      } catch (cause) {
        if (cancelled) return;
        if (cause instanceof ApiFailure && cause.unauthenticated) return;
        // A thread that no longer exists (deleted, or another browser profile) is not an
        // error state worth keeping: forget it and start clean.
        if (cause instanceof ApiFailure && cause.status === 404) {
          writeStoredThread(null);
          return;
        }
        setError(describe(cause));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [enabled, attach, refreshMessages]);

  // Teardown: the stream is the panel's, not the run's (§7's 断开 ≠ 取消). Closing the
  // reader is a disconnect; the run keeps going and is reattached on the next mount.
  useEffect(
    () => () => {
      handle.current?.close();
      handle.current = null;
    },
    [],
  );

  const send = useCallback(
    async (content: string): Promise<void> => {
      const text = content.trim();
      if (text === "" || sending) return;
      setSending(true);
      setError(null);
      try {
        let active = thread;
        if (active === null) {
          active = await createThread({});
          writeStoredThread(active.id);
          setThread(active);
        }
        // `client_msg_id` (§7's idempotency): a double submit or a reload mid-request
        // returns the same run_id instead of starting a second run.
        const accepted = await postMessage(active.id, {
          content: text,
          client_msg_id: newClientMsgId(),
        });
        await refreshMessages(active.id);
        attach(active.id, accepted.run_id);
      } catch (cause) {
        if (cause instanceof ApiFailure && cause.unauthenticated) {
          setError("your session expired — sign in again");
        } else if (cause instanceof ApiFailure && cause.status === 409) {
          // One active run per thread (§7): the panel surfaces it rather than queueing,
          // because "your message was not sent" must never look like "it is being thought
          // about".
          setError(cause.message);
        } else {
          setError(describe(cause));
        }
      } finally {
        setSending(false);
      }
    },
    [attach, refreshMessages, sending, thread],
  );

  const stop = useCallback(async (): Promise<void> => {
    const open = runs(chat).find((run) => !isRunOver(run));
    if (open === undefined) return;
    setCancelling(true);
    setError(null);
    try {
      // 幂等 (§7): the response separates the row's facts from what this call did, and
      // the run ends through the stream either way — this call does not close anything.
      await cancelRun(open.runId);
    } catch (cause) {
      setError(describe(cause));
    } finally {
      setCancelling(false);
    }
  }, [chat]);

  const reset = useCallback((): void => {
    handle.current?.close();
    handle.current = null;
    writeStoredThread(null);
    setThread(null);
    setMessages([]);
    setHistoryTruncated(false);
    // The "already refetched on terminal" memo is per-thread bookkeeping: leaving it
    // populated would make the next thread's first finished run look already handled.
    settledRef.current = new Set();
    setChat(emptyChat());
    setStream("idle");
    setError(null);
  }, []);

  // Terminal frame seen → refetch history, so the persisted rows (with their parts and
  // message ids) replace the streamed ones. Ordered after `refreshMessages`' set, and the
  // dedupe by message id makes the two renders agree regardless of which lands first.
  useEffect(() => {
    if (thread === null) return;
    const finished = runs(chat).filter(
      (run) => isRunOver(run) && !settledRef.current.has(run.runId),
    );
    if (finished.length === 0) return;
    for (const run of finished) settledRef.current.add(run.runId);
    void refreshMessages(thread.id).catch((cause) => setError(describe(cause)));
  }, [chat, thread, refreshMessages]);

  const open = runs(chat).some((run) => !isRunOver(run));
  const status: PanelStatus = !enabled
    ? "loading"
    : stream === "reconnecting"
      ? "reconnecting"
      : stream === "failed"
        ? "offline"
        : sending
          ? "sending"
          : cancelling
            ? "cancelling"
            : open
              ? "streaming"
              : "ready";

  // Memoised rather than computed inline: the panel's `rows` memo keys on this value, and a
  // fresh array identity every render would throw that memo away for no reason. `chat` is a
  // new object exactly when an event landed, which is the only time this can change.
  const liveRuns = useMemo(() => runs(chat), [chat]);

  return {
    thread,
    messages,
    historyTruncated,
    liveRuns,
    status,
    stream,
    error,
    send,
    stop,
    reset,
  };
}

/** The one place the panel turns a failure into a sentence. Codes are kept out of the
 *  copy except where the code *is* the explanation (`internal_error`). */
function describe(cause: unknown): string {
  if (cause instanceof ApiFailure) {
    if (cause.code === "network_error") return "cannot reach the service";
    if (cause.code === "malformed_response")
      return "the service returned an unexpected body";
    return cause.message;
  }
  return cause instanceof Error ? cause.message : "unknown error";
}
