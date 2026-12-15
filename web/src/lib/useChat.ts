"use client";

/**
 * The chat panel's state machine (T5.4's streaming panel, reshaped by T5.5's routing).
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
 * - **The URL is the thread.** T5.5 moved thread identity from `sessionStorage` to the
 *   route: `/chat/<id>` *is* the open thread, so reload reattaches without a stash and the
 *   sidebar can link. But Next may keep one component instance mounted when only the
 *   dynamic segment's *value`* changes (`/chat/A → /chat/B`), so this hook cannot assume
 *   `threadId` is constant: the panel state carries the thread id it belongs to, reads go
 *   through `view` (a mismatch renders `blank(threadId)` — which *is* the "loading the new
 *   thread" state, not a pile of effect resets), and every async write carries an epoch
 *   stamp that the boot effect invalidates on switch. A route change thus needs no
 *   reset-effect; the old thread's late arrivals are simply not the current view.
 * - **After a first send creates the thread, the panel replaces `/chat/new → /chat/<id>`.**
 *   Whether that remounts or reuses this instance, the next read is `getThread` with
 *   `active_run`, which re-attaches at `after=0` and replays durable frames through the
 *   same reducer — the path T5.4 already accepted for manual reloads, dedupe and all.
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
  steerThread,
  uploadAttachment,
} from "@/lib/api";
import { adoptAttachDraft } from "@/lib/attachDraft";
import { describe } from "@/lib/describe";
import { emptyChat, foldedRuns, isRunOver, reduce, runs } from "@/lib/reduce";
import type { ChatUiState, RunUi } from "@/lib/reduce";
import { openEventStream } from "@/lib/sse";
import type { EventStreamHandle, StreamStatus } from "@/lib/sse";
import { firstUserText, seedDerivedTitle } from "@/lib/titles";
import { notifyInterruptsChanged } from "@/lib/useInterrupts";
import { notifyThreadsChanged } from "@/lib/useThreads";
import type {
  AttachmentView,
  MessageView,
  ThreadDetail,
  ThreadView,
} from "@/types/generated/api";

/** `app/api/messages.py`'s `MAX_PAGE` (500) mirrored deliberately: asking for more than the
 *  server's ceiling is a 422, and asking for its default (50) would turn an ordinary thread
 *  into ten round trips. */
const HISTORY_PAGE = 500;

/** The walk's cap: 20 pages is 10 000 rows, which no thread of this product's shape reaches
 *  in practice. It exists so a pathological thread cannot turn mounting the panel into an
 *  unbounded request loop. Reaching it is *reported* (`historyTruncated`), never presented as
 *  "the whole conversation" — and because §7 pages forward only, a capped walk holds the
 *  oldest rows, which is what the banner then says. Anchored/backward history paging stays
 *  out of scope (the panel shows a prefix and says so, same as T5.4). */
const HISTORY_PAGES = 20;

/**
 * What one Enter did (T8.6). The panel needs the difference: on `failed` the composer keeps
 * its text, because the user's sentence was never sent and losing it to a 409 is the one
 * thing a chat input must not do.
 */
export type SendOutcome = "started" | "steered" | "failed" | "dropped";

export type PanelStatus =
  | "loading"
  | "ready"
  | "sending"
  | "streaming"
  | "reconnecting"
  | "cancelling"
  | "offline";

interface PanelData {
  /** The thread these fields belong to. Reads compare it against the route. */
  key: string | null;
  /** The opened thread, or null: none yet (bare `/chat/new`) / not finished loading /
   *  gone (`missing`). */
  thread: ThreadDetail | null;
  /** The route names a thread and the load has not answered yet. */
  loading: boolean;
  /** The route named a thread and the service 404'd it: a dead link, said as such. */
  missing: boolean;
  /** Persisted rows (history), ascending by `seq`. */
  messages: MessageView[];
  /** True when `HISTORY_PAGES` was exhausted: what is on screen is a prefix, not the
   *  whole thread. Stated rather than inferred, because "the top is missing" must never
   *  look like "the conversation started here". */
  historyTruncated: boolean;
  /** The live fold, for what history does not contain yet. */
  chat: ChatUiState;
  /** Stream transport state, kept separate from `status`: §7's 断开 ≠ 取消 means a dropped
   *  stream is not a stopped run, and the panel must be able to say exactly that. */
  stream: StreamStatus | "idle";
  error: string | null;
}

function blank(threadId: string | null): PanelData {
  return {
    key: threadId,
    thread: null,
    loading: threadId !== null,
    missing: false,
    messages: [],
    historyTruncated: false,
    chat: emptyChat(),
    stream: "idle",
    error: null,
  };
}

export interface ChatPanel {
  thread: ThreadDetail | null;
  loading: boolean;
  missing: boolean;
  messages: MessageView[];
  historyTruncated: boolean;
  liveRuns: RunUi[];
  /** Every run the fold holds, subagents included (T10.3) — the join set for the approval tray,
   *  never the transcript. */
  foldedRuns: RunUi[];
  status: PanelStatus;
  stream: StreamStatus | "idle";
  error: string | null;
  /** `attachments` are staged ids (§7's `[{attachment_id}]`), in the order the
   *  user wants them read. Ignored on the steering branch: a note is a
   *  correction to the open turn, and §7 gives it no attachments — the
   *  composer does not offer the button while a run is live. */
  send: (content: string, attachments?: string[]) => Promise<SendOutcome>;
  /** Stage one file for the current thread (T14.3's endpoint), creating the
   *  thread first when the panel is on bare `/chat` — the same birth `send`
   *  gives a first message, because an upload needs a thread to belong to.
   *  Progress is a 0..1 fraction for the chip; failures are `ApiFailure`. */
  upload: (
    file: File,
    onProgress?: (fraction: number) => void,
  ) => Promise<AttachmentView>;
  stop: () => Promise<void>;
  /** Re-read thread + history and re-attach if a run is still live — the button behind
   *  the "stream stopped before the run finished" strip. Catch-up is an API fact
   *  (`event_log`), not a page-lifecycle fact, so it runs in place of a reload. */
  retry: () => Promise<void>;
  reset: () => void;
}

/** `POST /threads` answers a `ThreadView`; the panel's state is the detail shape.
 *  A brand-new thread provably has no active run (nothing was ever submitted on it),
 *  so the widening is honest rather than an `as` on a nullable field. */
function asDetail(thread: ThreadView): ThreadDetail {
  // A brand-new thread has no in-process mode switch to report (T8.4's `ThreadModeStore` is
  // keyed on the thread id, which this one only just acquired), so its effective mode *is*
  // the row value — `effective_permission_mode` cannot be a guess here, and `null` for the
  // run is provable for the same reason: nothing has been submitted on it yet.
  return {
    ...thread,
    active_run: null,
    effective_permission_mode: thread.permission_mode,
  };
}

export function useChat(enabled: boolean, threadId: string | null): ChatPanel {
  const [panel, setPanel] = useState<PanelData>(() => blank(threadId));
  const [sending, setSending] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const handle = useRef<EventStreamHandle | null>(null);
  /** Runs whose terminal frame already triggered the history refetch. Re-stamped when a
   *  load lands for a new key (below), because "already refetched" is thread trivia. */
  const settledRef = useRef<{ key: string | null; runs: Set<string> }>({
    key: threadId,
    runs: new Set(),
  });
  /** Load/stream generation, bumped on boot-effect re-runs and resets: an async write
   *  from the previous thread cannot land on the next one's view. */
  const epoch = useRef(0);

  // The render-side key check: a panel still holding thread A's data reads as
  // `blank(B)` the moment the route names B — no effect writes needed to get there.
  const view = panel.key === threadId ? panel : blank(threadId);

  const patch = useCallback(
    (part: Partial<PanelData>): void => {
      setPanel((current) =>
        current.key === threadId ? { ...current, ...part } : current,
      );
    },
    [threadId],
  );

  /**
   * Load the whole persisted transcript.
   *
   * §7's `GET /threads/{id}/messages` pages *forward* by `seq` (`next_after_seq` is "ask
   * again from here"), so one page is the *oldest* rows — showing that and letting a live run
   * append below it would silently drop the recent conversation, which is the part the user
   * is looking for. Hence: walk the pages. `HISTORY_PAGES` caps the walk so a pathological
   * thread cannot make mounting the panel into an unbounded request loop; hitting the cap is
   * reported in state rather than passed off as the whole history.
   *
   * The walk doubles as the current thread's title seed: the first row of the first page is
   * the first user message (`lib/titles.ts` rule 1 — display-only, never sent back).
   */
  const refreshMessages = useCallback(
    async (id: string, mine: number): Promise<void> => {
      const collected: MessageView[] = [];
      let after = 0;
      let complete = false;
      for (let page = 0; page < HISTORY_PAGES; page += 1) {
        const result = await listMessages(id, {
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
      // Staleness gate is the epoch, not the key: on bare `/chat/new` the panel legitimately
      // holds a created thread whose id differs from its (null) key while the route
      // catches up, and every real switch bumps the epoch (boot cleanup / reset).
      if (mine !== epoch.current) return;
      setPanel((current) => ({
        ...current,
        messages: collected,
        historyTruncated: !complete,
      }));
      seedDerivedTitle(id, firstUserText(collected));
    },
    [],
  );

  /** Open (or re-open) the stream for one run. Idempotent by the reducer's dedupe, so
   *  calling this twice for the same run is allowed and costs a replay. */
  const attach = useCallback(
    (id: string, runId: string): void => {
      handle.current?.close();
      const mine = epoch.current;
      const alive = () => mine === epoch.current;
      const next = openEventStream({
        threadId: id,
        runId,
        after: 0,
        onEvent: (event) => {
          if (!alive()) return;
          setPanel((current) => ({
            ...current,
            chat: reduce(current.chat, event),
          }));
          if (
            event.type === "interrupt.raised" ||
            event.type === "interrupt.resolved"
          ) {
            // A wait opened or closed: the queue *reader* (T8.5's tray and badge) re-reads
            // it. The fold keeps its own copy of "this run is parked", but the count is a
            // fetch's business — boot expires pending rows without writing a frame at all
            // (T8.1), so a number built from events alone can stay wrong forever.
            notifyInterruptsChanged();
          }
          if (event.type === "message.steered") {
            // A note crossed into the model's context. Its row was durable from the moment the
            // POST returned, so this is not how the note *exists* — it is how a tab that did not
            // type it learns both halves: that the sentence is there, and that it was read.
            void refreshMessages(id, mine);
          }
        },
        onStatus: (status) => {
          if (!alive()) return;
          setPanel((current) => ({ ...current, stream: status }));
        },
        onProtocolIssue: (issue) => {
          // A frame that is not an envelope is a contract break, and the only place it
          // can be surfaced is here — the row is durable, so a reconnect will not fix it.
          if (!alive()) return;
          setPanel((current) => ({
            ...current,
            error: `unrecognised event on the stream (${issue.reason})`,
          }));
        },
      });
      handle.current = next;
    },
    [refreshMessages],
  );

  /** The boot read, shared with `retry` (which asks the same question later). */
  const loadThread = useCallback(async (): Promise<void> => {
    if (threadId === null) return;
    const mine = (epoch.current += 1);
    try {
      const detail = await getThread(threadId);
      if (mine !== epoch.current) return;
      settledRef.current = { key: threadId, runs: new Set() };
      // Full-object write, not a patch: this is where the key flips, so everything
      // that belonged to a previous `threadId` must visibly end here.
      setPanel(() => ({
        ...blank(threadId),
        thread: detail,
        loading: false,
      }));
      await refreshMessages(detail.id, mine);
      if (mine !== epoch.current) return;
      // `active_run` is the row-level truth (§7's detail response carries it exactly so
      // a client does not have to guess from a stream it has not opened yet).
      if (detail.active_run !== null) attach(detail.id, detail.active_run.id);
    } catch (cause) {
      if (mine !== epoch.current) return;
      if (cause instanceof ApiFailure && cause.unauthenticated) return;
      if (cause instanceof ApiFailure && cause.status === 404) {
        // A thread that does not exist (deleted, or someone else's id in the URL) is
        // not a transient error: the address is dead, and the panel says so with a way
        // back rather than retrying forever.
        setPanel(() => ({
          ...blank(threadId),
          missing: true,
          loading: false,
        }));
        return;
      }
      setPanel(() => ({
        ...blank(threadId),
        error: describe(cause),
        loading: false,
      }));
    }
  }, [attach, refreshMessages, threadId]);

  // Boot / thread switch. The cleanup is the switch's real teardown: the epoch bump
  // hides any stream still open for the previous thread, and closing the handle stops
  // its frames at the source (§7's 断开 ≠ 取消 — the run keeps going server-side).
  useEffect(() => {
    if (enabled && threadId !== null) void loadThread();
    return () => {
      epoch.current += 1;
      handle.current?.close();
      handle.current = null;
    };
  }, [enabled, loadThread, threadId]);

  // Unmount teardown, same rule as the switch.
  useEffect(
    () => () => {
      handle.current?.close();
      handle.current = null;
    },
    [],
  );

  const send = useCallback(
    async (
      content: string,
      attachments: string[] = [],
    ): Promise<SendOutcome> => {
      const text = content.trim();
      if (text === "" || sending || view.loading) return "dropped";
      const mine = epoch.current;
      setSending(true);
      patch({ error: null });
      try {
        const activeId = view.thread?.id ?? threadId;
        if (activeId === null) {
          // Bare `/chat`: the thread is created by its first message. The route change
          // is the panel's reaction to `thread` becoming non-null (see ChatPanel) —
          // nothing here navigates, so this hook stays drivable without a router.
          const created = asDetail(await createThread({}));
          if (mine !== epoch.current) return "dropped";
          setPanel((current) => ({ ...current, thread: created }));
          notifyThreadsChanged();
          return await startRun(created.id, text, attachments);
        }
        return await say(activeId, text, attachments);
      } catch (cause) {
        if (cause instanceof ApiFailure && cause.unauthenticated) {
          patch({ error: "your session expired — sign in again" });
        } else if (cause instanceof ApiFailure && cause.status === 409) {
          // One active run per thread (§7). Since T8.6 this is a *race*, not the normal
          // path: while a run is open the composer steers it, so a 409 here means the run
          // changed under the request. The server's own sentence is the useful one.
          patch({ error: cause.message });
        } else {
          patch({ error: describe(cause) });
        }
        return "failed";
      } finally {
        setSending(false);
      }

      /** Turn or note, decided by whether this thread has a run the panel can see. */
      async function say(
        id: string,
        body: string,
        attachments: string[],
      ): Promise<SendOutcome> {
        const open = runs(view.chat).find((run) => !isRunOver(run));
        // A note has no attachments (§7): the composer hides the button while
        // a run is live, so ids arriving here raced one open — they stay
        // staged and expire on their own (T14.4), never silently dropped
        // into a shape the endpoint does not have.
        if (open !== undefined) return await steer(id, body);
        return await startRun(id, body, attachments);
      }

      async function steer(id: string, body: string): Promise<SendOutcome> {
        try {
          await steerThread(id, {
            content: body,
            client_msg_id: newClientMsgId(),
          });
        } catch (cause) {
          // The race this branch exists for: the run ended between the fold's read and the
          // POST, and the server refused with `no_active_run`. The user's intent was to say
          // this to the agent, so it becomes the turn it should have been — the one fallback
          // that does not invent an action they did not ask for.
          if (
            cause instanceof ApiFailure &&
            cause.status === 409 &&
            cause.details["reason"] === "no_active_run"
          ) {
            // A note never carries attachments, so the turn it becomes does
            // not either — the ids the composer staged (if a run opened while
            // they sat there) stay staged and expire on their own.
            return await startRun(id, body, []);
          }
          throw cause;
        }
        // The note is a row now, so the read is what puts it on screen: no optimistic bubble
        // to reconcile, and the transcript's own grouping decides where it belongs.
        await refreshMessages(id, mine);
        if (mine !== epoch.current) return "dropped";
        notifyThreadsChanged();
        return "steered";
      }

      async function startRun(
        id: string,
        body: string,
        attachments: string[],
      ): Promise<SendOutcome> {
        // `client_msg_id` (§7's idempotency): a double submit or a reload mid-request
        // returns the same run_id instead of starting a second run.
        const accepted = await postMessage(id, {
          content: body,
          client_msg_id: newClientMsgId(),
          // Order is the user's stated intent (T14.5); the empty list is
          // omitted rather than sent — the field is optional on the wire.
          ...(attachments.length > 0
            ? {
                attachments: attachments.map((attachment_id) => ({
                  attachment_id,
                })),
              }
            : {}),
        });
        await refreshMessages(id, mine);
        if (mine !== epoch.current) return "dropped";
        attach(id, accepted.run_id);
        notifyThreadsChanged();
        return "started";
      }
    },
    [
      attach,
      patch,
      refreshMessages,
      sending,
      threadId,
      view.chat,
      view.loading,
      view.thread,
    ],
  );

  const stop = useCallback(async (): Promise<void> => {
    const open = runs(view.chat).find((run) => !isRunOver(run));
    if (open === undefined) return;
    setCancelling(true);
    patch({ error: null });
    try {
      // 幂等 (§7): the response separates the row's facts from what this call did, and
      // the run ends through the stream either way — this call does not close anything.
      await cancelRun(open.runId);
    } catch (cause) {
      patch({ error: describe(cause) });
    } finally {
      setCancelling(false);
    }
  }, [patch, view.chat]);

  const retry = useCallback(async (): Promise<void> => {
    if (!enabled || threadId === null) return;
    patch({ error: null });
    // Same read as boot, in place of a page reload. `loadThread` bumps the epoch, so
    // the stream it closes cannot be resurrected by a late frame.
    await loadThread();
  }, [enabled, loadThread, patch, threadId]);

  const reset = useCallback((): void => {
    epoch.current += 1;
    handle.current?.close();
    handle.current = null;
    setPanel(blank(threadId));
    setSending(false);
    setCancelling(false);
  }, [threadId]);

  // Terminal frame seen → refetch history, so the persisted rows (with their parts and
  // message ids) replace the streamed ones. Ordered after `refreshMessages`' set, and the
  // dedupe by message id makes the two renders agree regardless of which lands first.
  useEffect(() => {
    if (view.thread === null) return;
    const finished = runs(view.chat).filter(
      (run) => isRunOver(run) && !settledRef.current.runs.has(run.runId),
    );
    if (finished.length === 0) return;
    for (const run of finished) settledRef.current.runs.add(run.runId);
    // The refetch is the effect's external-system read; the state write waits for it.
    // The sidebar cares too (a settled run moves the thread row), hence the notify.
    refreshMessages(view.thread.id, epoch.current).then(
      () => notifyThreadsChanged(),
      (cause: unknown) => patch({ error: describe(cause) }),
    );
  }, [patch, refreshMessages, view.chat, view.thread]);

  // T14.8: stage a file for the composer's chips. Thread resolution mirrors
  // `send`'s (bare `/chat` births the thread on first use — an upload needs a
  // thread to belong to). No epoch check here on purpose: the result is
  // consumed by the chip that asked, not by panel state — a user who switched
  // threads mid-upload has already remounted the composer and lost the chip.
  const upload = useCallback(
    async (
      file: File,
      onProgress?: (fraction: number) => void,
    ): Promise<AttachmentView> => {
      let id = view.thread?.id ?? threadId;
      if (id === null) {
        const created = asDetail(await createThread({}));
        setPanel((current) => ({ ...current, thread: created }));
        notifyThreadsChanged();
        // The chips already staged on bare `/chat` belong to the thread this
        // upload just birthed — adopt them BEFORE the panel/route flip can
        // remount the composer, so its tray is never observed as empty
        // mid-upload (the store and its reasoning live in lib/attachDraft).
        adoptAttachDraft(created.id);
        id = created.id;
      }
      return await uploadAttachment(id, file, onProgress);
    },
    [threadId, view.thread],
  );

  const openRuns = runs(view.chat).some((run) => !isRunOver(run));
  const status: PanelStatus = !enabled
    ? "loading"
    : view.loading
      ? "loading"
      : view.stream === "reconnecting"
        ? "reconnecting"
        : view.stream === "failed"
          ? "offline"
          : sending
            ? "sending"
            : cancelling
              ? "cancelling"
              : openRuns
                ? "streaming"
                : "ready";

  // Memoised rather than computed inline: the panel's `rows` memo keys on this value, and a
  // fresh array identity every render would throw that memo away for no reason. `chat` is a
  // new object exactly when an event landed, which is the only time this can change.
  const liveRuns = useMemo(() => runs(view.chat), [view.chat]);
  // The fold *including* delegated runs (T10.3). Deliberately not `liveRuns`: the transcript
  // renders the conversation the user is having, while this answers the other question — which
  // runs belong to this thread — and a subagent's approval is a wait of this thread's.
  const folded = useMemo(() => foldedRuns(view.chat), [view.chat]);

  return {
    thread: view.thread,
    loading: view.loading,
    missing: view.missing,
    messages: view.messages,
    historyTruncated: view.historyTruncated,
    liveRuns,
    foldedRuns: folded,
    status,
    stream: view.stream,
    error: view.error,
    send,
    upload,
    stop,
    retry,
    reset,
  };
}
