"use client";

/**
 * The chat shell's left rail (T5.5's thread 列表/切换 + capabilities 侧栏).
 *
 * Two jobs, one component: navigate threads, and answer "what can this agent actually
 * do" without the user asking. Both are read-mostly and both fail the same honest way —
 * a strip with a retry button, never a silent empty list, because "no threads" and "I
 * could not read the threads" look identical otherwise and only one of them is a lie.
 *
 * Thread rows show `threadLabel` (server title → derived first-message excerpt →
 * "new thread"); the derived part arrives asynchronously (`useThreads` fills it and
 * bumps `titlesTick`, which re-renders this component and re-reads the cache). Switching
 * is a plain route push — `/chat/<id>` is the whole state of "which thread" (T5.5 moved
 * this out of sessionStorage; see `useChat`).
 *
 * The mobile drawer is this component's own state — trigger, scrim, and panel all live
 * here, so the shell layout passes no callbacks (and `use client` exports keep their
 * props serializable). On `md+` the aside is a static flex child; below that it is a
 * off-canvas fixed panel the ☰ button slides in.
 */

import Link from "next/link";
import { useState } from "react";
import { useRouter } from "next/navigation";

import { CapabilitiesPanel } from "@/components/CapabilitiesPanel";
import { useActiveThread } from "@/lib/activeThread";
import { badge, waitingRunIds } from "@/lib/interrupts";
import { formatRelative } from "@/lib/time";
import { threadLabel } from "@/lib/titles";
import { useCapabilities } from "@/lib/useCapabilities";
import { useInterrupts } from "@/lib/useInterrupts";
import { useSession } from "@/lib/useSession";
import { useThreads } from "@/lib/useThreads";

export function Sidebar() {
  const router = useRouter();
  // From the module store, NOT `usePathname`: a URL-data hook here re-suspends the
  // layout subtree under cacheComponents and wedges the "new thread" push (see
  // `lib/activeThread.ts` and `chat/layout.tsx`).
  const activeThreadId = useActiveThread();
  const [open, setOpen] = useState(false);
  const { state, user, signOut } = useSession();
  const threads = useThreads(state === "authenticated");
  const caps = useCapabilities(state === "authenticated");
  // The pending-wait badge (T8.5). Counted from the queue *read*, never from the stream:
  // boot expires pending rows without writing a frame (T8.1), so an event-derived number can
  // be wrong forever and look authoritative while it is.
  const interrupts = useInterrupts(state === "authenticated");
  const waiting = badge(interrupts.state);
  const parked = waitingRunIds(interrupts.state);
  const authenticated = state === "authenticated";
  const close = () => setOpen(false);

  // Navigation is `<Link>`, not `router.push`. The browser smoke found that an
  // imperative push issued in the same tick as a run's terminal-frame state burst
  // (panel refetch + `notifyThreadsChanged` → sidebar refresh + title fill) never
  // committed its RSC request under `cacheComponents` — the "new thread" click did
  // nothing (5/5). `<Link>` routes through Next's own prefetch/transition pipeline
  // instead of a caller-timed push, which does not wedge, and gains prefetch,
  // cmd/middle-click, and correct hover-for-free behavior. Sign-out keeps `router`
  // because it is a side-effecting POST-then-navigate, not an anchor.

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label="open thread list"
        className="fixed left-2 top-2 z-50 rounded-md border border-stone-300 bg-white px-2 py-1 text-xs text-stone-700 shadow-sm md:hidden"
      >
        ☰ threads{waiting.count > 0 ? ` · ${waiting.count}` : ""}
      </button>
      {open ? (
        <div
          className="fixed inset-0 z-30 bg-stone-900/30 md:hidden"
          onClick={close}
          aria-hidden
        />
      ) : null}
      <aside
        className={`fixed inset-y-0 left-0 z-40 flex w-72 transform flex-col border-r border-stone-200 bg-stone-100 transition-transform md:static md:z-auto md:translate-x-0 ${
          open ? "translate-x-0" : "-translate-x-full"
        }`}
      >
        <div className="flex items-center justify-between gap-2 px-3 py-3">
          <span className="flex items-center gap-2 text-base font-semibold">
            vanilla-agent
            {waiting.count > 0 ? (
              // "N waiting" is the whole point of the chip: a run is parked and will sit
              // there until its deadline. `truncated` is the server's "this page was full", so
              // a full one prints `N+` instead of a number nobody promised is the total.
              <span className="rounded-full bg-amber-500 px-1.5 py-0.5 text-[10px] font-semibold leading-none text-white">
                {waiting.count}
                {waiting.truncated ? "+" : ""} waiting
              </span>
            ) : null}
          </span>
        </div>

        {/* The two navigation verbs, full-width and stacked: they are the
            only ways OUT of the thread list, so they read as a block of
            their own above it rather than as header chrome. Flat on the
            rail's own background (hover one shade deeper), content
            left-aligned like the thread rows below — monochrome glyphs,
            not emoji, per the house stone palette. */}
        <div className="space-y-1.5 px-3 pb-2">
          <Link
            href="/chat/new"
            onClick={close}
            className="flex w-full items-center gap-1.5 rounded-md bg-stone-100 px-2.5 py-1.5 text-sm font-medium text-stone-700 hover:bg-stone-200"
          >
            <span aria-hidden>✎</span> New chat
          </Link>
          <Link
            href="/workspace"
            onClick={close}
            className="flex w-full items-center gap-1.5 rounded-md bg-stone-100 px-2.5 py-1.5 text-sm font-medium text-stone-700 hover:bg-stone-200"
          >
            <span aria-hidden>▤</span> Open workspace
          </Link>
        </div>

        <nav
          aria-label="threads"
          className="min-h-0 flex-1 overflow-y-auto px-2"
        >
          {!authenticated ? (
            <p className="px-2 py-1 text-xs text-stone-400">
              {state === "checking"
                ? "checking your session…"
                : state === "unreachable"
                  ? "cannot reach the service"
                  : "not signed in"}
            </p>
          ) : threads.status === "loading" ? (
            <p className="px-2 py-1 text-xs text-stone-400">loading threads…</p>
          ) : threads.status === "failed" ? (
            <div className="mx-1 my-1 flex items-center justify-between gap-2 rounded-md border border-red-200 bg-red-50 px-2 py-1.5 text-xs text-red-800">
              <span className="min-w-0 truncate">
                could not load threads — {threads.error ?? "unreachable"}
              </span>
              <button
                type="button"
                onClick={() => void threads.refresh()}
                className="shrink-0 underline"
              >
                retry
              </button>
            </div>
          ) : threads.threads.length === 0 ? (
            <p className="px-2 py-1 text-xs text-stone-400">
              no threads yet — your first message starts one
            </p>
          ) : (
            <ul className="flex flex-col gap-0.5">
              {threads.threads.map((thread) => {
                const active = thread.id === activeThreadId;
                // Which thread a wait belongs to is answerable here without a new endpoint:
                // §7's `ThreadView.last_run_id` is the parked run (one active run per thread),
                // and the queue rows carry their `run_id`. A thread whose run moved on simply
                // stops matching, and the header chip still counts it.
                const parkedHere =
                  thread.last_run_id !== null && parked.has(thread.last_run_id);
                return (
                  <li key={thread.id}>
                    <Link
                      href={`/chat/${encodeURIComponent(thread.id)}`}
                      onClick={close}
                      aria-current={active ? "page" : undefined}
                      className={
                        active
                          ? "block w-full rounded-md bg-stone-200 px-2 py-1.5 text-left"
                          : "block w-full rounded-md px-2 py-1.5 text-left hover:bg-stone-200/60"
                      }
                    >
                      <span className="flex items-baseline gap-1.5">
                        <span className="min-w-0 flex-1 truncate text-[13px] text-stone-800">
                          {threadLabel(thread.id, thread.title)}
                        </span>
                        {parkedHere ? (
                          <span
                            aria-label="waiting for an answer"
                            title="waiting for an answer"
                            className="shrink-0 self-center rounded-full bg-amber-500 px-1.5 py-0.5 text-[10px] font-semibold leading-none text-white"
                          >
                            ⚐
                          </span>
                        ) : null}
                      </span>
                      <span className="block truncate text-[11px] text-stone-500">
                        {formatRelative(thread.updated_at)} · {thread.model}
                      </span>
                    </Link>
                  </li>
                );
              })}
              {threads.nextCursor !== null ? (
                <li>
                  <button
                    type="button"
                    onClick={() => void threads.loadMore()}
                    disabled={threads.paging}
                    className="w-full px-2 py-1 text-left text-xs text-sky-700 underline disabled:opacity-50"
                  >
                    {threads.paging ? "loading…" : "load more"}
                  </button>
                </li>
              ) : null}
              {threads.error !== null && threads.status === "ready" ? (
                <li className="px-2 py-1 text-[11px] text-amber-700">
                  last page failed: {threads.error}
                </li>
              ) : null}
            </ul>
          )}
        </nav>

        <div className="max-h-[40%] overflow-y-auto border-t border-stone-200 px-3 py-2">
          <details open>
            <summary className="cursor-pointer select-none text-[11px] font-semibold uppercase tracking-wide text-stone-500">
              capabilities
            </summary>
            <CapabilitiesPanel
              status={caps.status}
              error={caps.error}
              data={caps.data}
              onRetry={caps.retry}
            />
          </details>
        </div>

        <footer className="border-t border-stone-200 px-3 py-2.5 text-xs">
          <p
            className="truncate text-stone-700"
            title={user?.email ?? undefined}
          >
            {user?.email ?? "not signed in"}
          </p>
          <button
            type="button"
            className="mt-1 text-stone-600 hover:underline"
            onClick={() =>
              void signOut()
                .then(() => {
                  close();
                  router.replace("/login");
                })
                .catch(() => {
                  // Same rule as T5.4's header: a failed sign-out probably leaves the
                  // server-side session live, so staying put (drawer open, email shown)
                  // beats pretending the account is signed out of the screen only.
                })
            }
          >
            sign out
          </button>
        </footer>
      </aside>
    </>
  );
}
