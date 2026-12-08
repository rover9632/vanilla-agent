"use client";

/**
 * The pending-wait queue for this tab (docs/plan.md §9 T8.5).
 *
 * The thin half of the approval UI: it reads `GET /interrupts?status=pending`, holds one
 * `QueueState` from `lib/interrupts.ts`, and posts answers. Every decision — what a row
 * means, which button is in flight, what an expiry says — is a pure transition in that
 * module, so this file has no logic a test would need a DOM to reach.
 *
 * Three things set the trigger timing, and the first is the reason there is no poll:
 *
 * - **A frame on the stream.** `useChat` fires `INTERRUPTS_CHANGED_EVENT` when it folds an
 *   `interrupt.raised` / `interrupt.resolved` frame, which re-reads the queue. The event is
 *   a *nudge*, never the count: boot expires stale waits silently (T8.1), so only the read
 *   can be the badge's source.
 * - **This tab's own answer.** After a `POST /resolve` the queue moved by definition.
 * - **The tab coming back.** §7 has no push channel for "another tab answered this", and
 *   a run parked while you were on a different tab is exactly the case that must not sit
 *   invisible; a focus re-read is one request, not a timer.
 *
 * The clock is a second hand that only runs while something is pending, because a card's
 * countdown is the row's own `timeout_at` — and when a deadline passes in view, the store
 * drops the row rather than rendering a negative timer.
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { ApiFailure, listInterrupts, resolveInterrupt } from "@/lib/api";
import { describe } from "@/lib/describe";
import {
  beginResolve,
  clearOutcome,
  dismissCard,
  emptyQueue,
  expireOverdue,
  isOverdue,
  mergeFailure,
  mergePage,
  resolveDelivered,
  resolveRejected,
  restoreCard,
  restoreCards,
  type QueueState,
  type Rejection,
} from "@/lib/interrupts";
import type {
  Interrupt,
  ResolveBody,
  ResolveResponse,
} from "@/types/generated/api";

/** Fired when the queue should be re-read: an interrupt frame landed, or this tab answered
 *  one. The same mechanism T5.5 uses for the thread list (`useThreads`), for the same
 *  reason — two component trees (the panel and the sidebar) need the fact and share no
 *  provider. */
export const INTERRUPTS_CHANGED_EVENT = "vanilla:interrupts-changed";

export function notifyInterruptsChanged(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(INTERRUPTS_CHANGED_EVENT));
  }
}

/** `>= 1` while any row is pending, `null` otherwise: the interval exists to move
 *  countdowns and to notice deadlines passing, and it is pointless (and wake-worthy on a
 *  laptop) when the tray is empty. */
const TICK_MS = 1000;

/** How tightly re-reads coalesce. A batched `ask_user` writes several `interrupt.raised`
 *  frames in a row, and the sidebar and the panel each answer a frame with a read — without a
 *  window that is eight requests for four questions. Leading edge reads immediately (the
 *  first card should appear at once); the trailing one catches anything the burst hid. */
const COALESCE_MS = 300;

/** How long an outcome line stays on screen. Long enough to read one short sentence once,
 *  short enough that the tray does not accumulate a log of yesterday's clicks: the line is a
 *  receipt, not a transcript. `outcomesFor`'s cap keeps the same promise from the store side. */
const OUTCOME_TTL_MS = 3000;

export interface InterruptsView {
  state: QueueState;
  /** The tab's clock, updated once a second while anything is pending. Passed to the pure
   *  helpers rather than read from `Date.now()` inside them, so a test pins the wording of
   *  a countdown without waiting for one. */
  now: number;
  /** Read now (boot, a retry click, after an answer). */
  refresh: () => void;
  /** Read at the edge of a burst: what the stream frames and the focus handler use. */
  refreshSoon: () => void;
  /** Post an answer. Resolves with the service's report of what the answer did (so the
   *  caller can re-attach after a cross-restart resume) or `null` when it failed — the
   *  failure sentence is already in the store, on the card. */
  answer: (
    row: Interrupt,
    body: ResolveBody,
    choice: string,
  ) => Promise<ResolveResponse | null>;
  dismiss: (id: string) => void;
  restore: (id: string) => void;
  restoreAll: () => void;
  /** Drop one outcome line now; each line also drops itself after `OUTCOME_TTL_MS`. */
  acknowledge: (id: string) => void;
}

export function useInterrupts(enabled: boolean): InterruptsView {
  const [state, setState] = useState<QueueState>(emptyQueue);
  const [now, setNow] = useState(() => Date.now());
  const epoch = useRef(0);
  const lastRead = useRef(0);
  const trailing = useRef<number | null>(null);
  /** The queue as of the last render, for the timer's expiry sweep: a `setInterval` closure
   *  reads the state its render saw, and a sweep has to read the *current* queue. Written in
   *  an effect (a ref assigned during render is exactly what React's own rules forbid). */
  const stateRef = useRef(state);

  const refresh = useCallback((): void => {
    const mine = (epoch.current += 1);
    lastRead.current = Date.now();
    listInterrupts({ status: "pending" }).then(
      (page) => {
        if (mine !== epoch.current) return;
        setState((current) => mergePage(current, page));
      },
      (cause: unknown) => {
        if (mine !== epoch.current) return;
        setState((current) => mergeFailure(current, describe(cause)));
      },
    );
  }, []);

  // Burst-coalesced sibling of `refresh`. Kept as a second entry point rather than making
  // `refresh` itself late: a retry click and a post-answer re-read should not be queued.
  const refreshSoon = useCallback((): void => {
    const wait = COALESCE_MS - (Date.now() - lastRead.current);
    if (wait <= 0) {
      refresh();
      return;
    }
    if (trailing.current !== null) return;
    trailing.current = window.setTimeout(() => {
      trailing.current = null;
      refresh();
    }, wait);
  }, [refresh]);

  /** id → its fade timer, for the outcome receipts. Scheduled from the *state* rather than
   *  from the code that appends an outcome, because the append happens inside a `setState`
   *  updater and a timer is a side effect. The entry is deleted when it fires, so a row that
   *  re-appears under the same id (a replay after a 409) gets a fresh window. */
  const fades = useRef<Map<string, number>>(new Map());

  useEffect(
    () => () => {
      if (trailing.current !== null) window.clearTimeout(trailing.current);
    },
    [],
  );

  useEffect(() => {
    const live = new Set(state.outcomes.map((outcome) => outcome.id));
    for (const outcome of state.outcomes) {
      if (fades.current.has(outcome.id)) continue;
      fades.current.set(
        outcome.id,
        window.setTimeout(() => {
          fades.current.delete(outcome.id);
          setState((current) => clearOutcome(current, outcome.id));
        }, OUTCOME_TTL_MS),
      );
    }
    // A line that left for another reason — acknowledged by hand, or pushed out by the
    // store's cap — must not keep a timer whose callback would then fire pointlessly.
    for (const [id, handle] of [...fades.current]) {
      if (live.has(id)) continue;
      window.clearTimeout(handle);
      fades.current.delete(id);
    }
  }, [state.outcomes]);

  useEffect(() => {
    const timers = fades.current;
    return () => {
      timers.forEach((handle) => window.clearTimeout(handle));
      timers.clear();
    };
  }, []);

  // The queue is only meaningful to a signed-in tab, and `/auth/me` has not answered yet
  // when `enabled` is false: an unauthenticated 401 here would paint an error strip over a
  // login page.
  useEffect(() => {
    if (!enabled) return;
    refresh();
  }, [enabled, refresh]);

  useEffect(() => {
    if (!enabled) return;
    const onChange = (): void => refreshSoon();
    window.addEventListener(INTERRUPTS_CHANGED_EVENT, onChange);
    return () => window.removeEventListener(INTERRUPTS_CHANGED_EVENT, onChange);
  }, [enabled, refreshSoon]);

  useEffect(() => {
    if (!enabled) return;
    // §7's 断开 ≠ 取消 applies to the tab too: a parked run outlived this document being
    // in a background tab, and the queue may have moved while it did.
    const onVisible = (): void => {
      if (document.visibilityState === "visible") refreshSoon();
    };
    window.addEventListener("focus", onVisible);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.removeEventListener("focus", onVisible);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [enabled, refreshSoon]);

  useEffect(() => {
    stateRef.current = state;
  }, [state]);

  const pendingCount = Object.keys(state.pending).length;

  // The countdown's second hand, and with it the local expiry sweep: a deadline that passes
  // while the card is on screen ends the wait as far as this tab can know (`timeout_at` is
  // the row's own field, and the service's sweep will agree). `refresh()` afterwards is what
  // turns that guess back into a read.
  useEffect(() => {
    if (!enabled || pendingCount === 0) return;
    const timer = window.setInterval(() => {
      const at = Date.now();
      setNow(at);
      const overdue = Object.values(stateRef.current.pending)
        .filter((row) => isOverdue(row.timeout_at, at))
        .map((row) => row.id);
      if (overdue.length === 0) return;
      setState((current) => expireOverdue(current, overdue));
      refreshSoon();
    }, TICK_MS);
    return () => window.clearInterval(timer);
  }, [enabled, pendingCount, refreshSoon]);

  const answer = useCallback(
    async (
      row: Interrupt,
      body: ResolveBody,
      choice: string,
    ): Promise<ResolveResponse | null> => {
      setState((current) => beginResolve(current, row.id, choice));
      try {
        const response = await resolveInterrupt(row.id, body);
        setState((current) => resolveDelivered(current, row.id, response));
        return response;
      } catch (cause) {
        const rejection: Rejection =
          cause instanceof ApiFailure
            ? {
                status: cause.status,
                code: cause.code,
                message: cause.message,
              }
            : {
                // Not an `ApiFailure` at all (a bug, or a non-`fetch` rejection). The
                // `network_error` label is the one the store already classifies as
                // "keep the card, say it could not be delivered".
                status: 0,
                code: "network_error",
                message: describe(cause),
              };
        setState((current) =>
          resolveRejected(current, row.id, row.run_id, rejection),
        );
        return null;
      } finally {
        // The queue moved either way — an accepted answer left it, and a 409 means the row
        // ended by itself. Re-reading is what makes the badge true again rather than
        // whatever this tab guessed.
        refresh();
      }
    },
    [refresh],
  );

  const dismiss = useCallback((id: string): void => {
    setState((current) => dismissCard(current, id));
  }, []);

  const restore = useCallback((id: string): void => {
    setState((current) => restoreCard(current, id));
  }, []);

  const restoreAll = useCallback((): void => {
    setState((current) => restoreCards(current));
  }, []);

  const acknowledge = useCallback((id: string): void => {
    setState((current) => clearOutcome(current, id));
  }, []);

  return {
    state,
    now,
    refresh,
    refreshSoon,
    answer,
    dismiss,
    restore,
    restoreAll,
    acknowledge,
  };
}
