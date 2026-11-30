"use client";

/**
 * The thread list for the sidebar (T5.5's 列表/切换).
 *
 * §7's `GET /threads` is keyset-paged on `(updated_at, id)` newest-first and hands an
 * opaque `next_cursor` only when the page was full, so the walk shape here is the
 * server's: page 1 replaces, `loadMore` appends and trusts the cursor. There is no
 * polling — the list is re-read when something in *this* tab changed it (the
 * `THREADS_CHANGED_EVENT` below) or when the sidebar remounts; activity in another tab
 * shows up on the next of those, which for a single-user-per-browser tool is the
 * honest staleness, not a bug to paper over with a timer.
 *
 * Derived titles (`lib/titles.ts`) are filled here rather than in the component: the
 * walk pages in batches, and `titlesTick` exists so the sidebar re-renders exactly
 * when a fill actually named something.
 *
 * Every state write sits inside a promise callback, not a synchronous effect frame —
 * which is both what the react-hooks lint demands of effects and the shape that makes
 * the epoch guard meaningful (the write happens exactly when its response lands).
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { listThreads } from "@/lib/api";
import { describe } from "@/lib/describe";
import { fillDerivedTitles } from "@/lib/titles";
import type { ThreadListResponse, ThreadView } from "@/types/generated/api";

/** Fired by the chat panel when this tab changed the set or its order (a thread was
 *  created, a run settled). A `window` event rather than a shared context: the sidebar
 *  lives in the chat layout and the panel in the page below it, and T5.4's rule of one
 *  `useSession` per consumer still holds — a store two trees share would be the first
 *  provider in this app, and this is not the change that justifies introducing one. */
export const THREADS_CHANGED_EVENT = "vanilla:threads-changed";

export function notifyThreadsChanged(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(THREADS_CHANGED_EVENT));
  }
}

export type ThreadsStatus = "loading" | "ready" | "failed";

export interface ThreadsView {
  threads: ThreadView[];
  /** null once the walk is at the end (a short page never yields a cursor, §7). */
  nextCursor: string | null;
  status: ThreadsStatus;
  /** A `loadMore` is in flight (page 1's in-flight state is `status: "loading"`). */
  paging: boolean;
  error: string | null;
  /** Bumped when `fillDerivedTitles` named something new — the signal to re-render. */
  titlesTick: number;
  refresh: () => void;
  loadMore: () => void;
}

export function useThreads(enabled: boolean): ThreadsView {
  const [threads, setThreads] = useState<ThreadView[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [status, setStatus] = useState<ThreadsStatus>("loading");
  const [paging, setPaging] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [titlesTick, setTitlesTick] = useState(0);
  /** Stale-response guard: `refresh` (event-driven) and `loadMore` (user-driven) can
   *  interleave, and a page-2 response that lands after a refresh must not append to
   *  a list the refresh already replaced. */
  const epoch = useRef(0);

  const fill = useCallback((list: ThreadView[]): void => {
    fillDerivedTitles(list).then(
      (seeded) => {
        if (seeded > 0) setTitlesTick((tick) => tick + 1);
      },
      () => {
        // The filler swallows per-thread failures already; reaching here means a bug
        // in the filler itself. A sidebar of fallback labels is the right response.
      },
    );
  }, []);

  const refresh = useCallback((): void => {
    const mine = (epoch.current += 1);
    listThreads().then(
      (page: ThreadListResponse) => {
        if (mine !== epoch.current) return;
        setThreads(page.threads);
        setNextCursor(page.next_cursor);
        setStatus("ready");
        setError(null);
        fill(page.threads);
      },
      (cause: unknown) => {
        if (mine !== epoch.current) return;
        setStatus("failed");
        setError(describe(cause));
      },
    );
  }, [fill]);

  const loadMore = useCallback((): void => {
    const mine = epoch.current;
    const cursor = nextCursor;
    if (cursor === null || paging) return;
    setPaging(true);
    listThreads({ cursor }).then(
      (page) => {
        setPaging(false);
        if (mine !== epoch.current) return;
        setThreads((current) => {
          const seen = new Set(current.map((thread) => thread.id));
          return [
            ...current,
            ...page.threads.filter((thread) => !seen.has(thread.id)),
          ];
        });
        setNextCursor(page.next_cursor);
        fill(page.threads);
      },
      (cause: unknown) => {
        setPaging(false);
        if (mine !== epoch.current) return;
        // Paging failures are inline, not a list-wide error state: what is on screen
        // is still true, only incomplete.
        setError(describe(cause));
      },
    );
  }, [fill, nextCursor, paging]);

  useEffect(() => {
    if (enabled) refresh();
  }, [enabled, refresh]);

  // Cross-tree refresh: the panel fires this after creating a thread or settling a run.
  useEffect(() => {
    if (!enabled) return;
    const onChange = (): void => refresh();
    window.addEventListener(THREADS_CHANGED_EVENT, onChange);
    return () => window.removeEventListener(THREADS_CHANGED_EVENT, onChange);
  }, [enabled, refresh]);

  return {
    threads,
    nextCursor,
    status,
    paging,
    error,
    titlesTick,
    refresh,
    loadMore,
  };
}
