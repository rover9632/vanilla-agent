"use client";

/**
 * Which thread is on screen — for the sidebar's active-row highlight (T5.5).
 *
 * A module store surfaced through `useSyncExternalStore`, deliberately NOT
 * `usePathname()`. The browser smoke found that consuming router URL-data inside the
 * client chat layout — under `cacheComponents`' PPR — re-suspended the layout subtree on
 * navigation and wedged `router.push` (see `next.config.ts`, where `cacheComponents` is
 * now off). Even with that config off, keeping this layout free of router data is the
 * simpler invariant: the active id is one string, the panel is the only writer, and the
 * store decouples them without any component subscribing to route internals.
 *
 * The write path is one-directional: `ChatPanel` publishes the id it mounted with (and
 * after a first-send creates a thread). `readFromLocation` seeds the store on first
 * subscribe so a deep link / reload is correct even before that publish effect lands.
 * `getServerSnapshot` returns null so the prerender and the hydration pass agree (the
 * real value arrives on the client effect, avoiding a hydration mismatch).
 */

import { useSyncExternalStore } from "react";

let current: string | null = null;
const subscribers = new Set<() => void>();

/** The pathname grammar of our own routes — `/chat/<encoded id>`, `/chat/new`, or
 *  `/chat`. `new` is the no-thread sentinel (see `[threadId]/page.tsx`), so it reads as
 *  null: no sidebar row has id `new`, and the active highlight stays clear. */
export function readFromLocation(): string | null {
  if (typeof window === "undefined") return null;
  const match = /^\/chat\/([^/]+)\/?$/.exec(window.location.pathname);
  if (!match) return null;
  const id = decodeURIComponent(match[1]);
  return id === "new" ? null : id;
}

export function setActiveThread(threadId: string | null): void {
  if (threadId === current) return;
  current = threadId;
  for (const notify of subscribers) notify();
}

function subscribe(onStoreChange: () => void): () => void {
  // Cold-start seed: on a deep link or reload the store is still null when the sidebar
  // first subscribes (the panel's publish effect may not have run yet), so read the URL.
  if (current === null) {
    const seeded = readFromLocation();
    if (seeded !== null) current = seeded;
  }
  subscribers.add(onStoreChange);
  return () => {
    subscribers.delete(onStoreChange);
  };
}

export function useActiveThread(): string | null {
  return useSyncExternalStore(
    subscribe,
    () => current,
    () => null,
  );
}
