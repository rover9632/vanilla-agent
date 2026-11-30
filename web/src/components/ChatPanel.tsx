"use client";

/**
 * The transcript panel body (T5.4's `/chat` screen, T5.5's `/chat(/[threadId])?` body).
 *
 * Moved out of the page file because two routes now mount it (`/chat` and
 * `/chat/<threadId>`), and the shell layout wraps both — the page components are one
 * argument each. Everything T5.4 reasoned about (transcript = history ∪ live fold,
 * refetch at the terminal frame, 断开 ≠ 取消) lives in `useChat` and stands unchanged;
 * what changed here is where the thread id comes from (the route) and the three states
 * routing makes new:
 *
 * - **created-here → follow the route**: after a first send creates the thread, the URL
 *   follows (`/chat/new → /chat/<id>`). Whether Next remounts this panel or reuses it for
 *   the new param, `useChat` handles both (its state is keyed to the thread id), and the
 *   thread re-attaches from `active_run` exactly as a reload would — T5.4's acceptance
 *   path, so the follow rides a tested route rather than a special one.
 * - **dead link**: `/chat/<id>` for a thread that 404s says so with a way back. It used
 *   to silently forget the stored id; an addressable URL has to own the "this address
 *   goes nowhere" case instead of hiding it.
 * - **stream exhausted its retries**: the strip's advice used to be "reload to catch
 *   up"; now it is a button that re-reads the thread and re-attaches, because catch-up
 *   is an API fact (`event_log`), not a page-lifecycle fact.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";

import { MessageRow, fromBubble, fromHistory } from "@/components/MessageRow";
import { setActiveThread } from "@/lib/activeThread";
import { threadLabel } from "@/lib/titles";
import { useChat } from "@/lib/useChat";
import { useSession } from "@/lib/useSession";

export function ChatPanel({ threadId }: { threadId: string | null }) {
  const router = useRouter();
  const { state, user, error: sessionError, signOut } = useSession();
  const chat = useChat(state === "authenticated", threadId);
  const [headerError, setHeaderError] = useState<string | null>(null);

  useEffect(() => {
    if (state === "anonymous") router.replace("/login");
  }, [state, router]);

  // Publish the on-screen thread to the sidebar-highlight store. Prefer the loaded
  // thread's id (covers first-send before the route catches up) else the route's id
  // (covers deep link / sidebar switch before history loads). The store also self-seeds
  // from `location`, so this is the authoritative update, not the only source.
  const activeId = chat.thread?.id ?? threadId;
  useEffect(() => {
    setActiveThread(activeId);
  }, [activeId]);

  // The route follows the thread, one way only: never the reverse (that is `useChat`'s
  // boot on `threadId`). A thread created by the first send lands here.
  useEffect(() => {
    if (threadId === null && chat.thread !== null) {
      router.replace(`/chat/${encodeURIComponent(chat.thread.id)}`);
    }
  }, [threadId, chat.thread, router]);

  const rows = useMemo(() => {
    const persisted = new Set(chat.messages.map((message) => message.id));
    const history = chat.messages.map(fromHistory);
    const live = chat.liveRuns.flatMap((run) => {
      const shown = run.bubbles.filter(
        // The reducer reports the row id the moment the loop persisted it, so "already on
        // screen" is an exact test rather than a guess about timing.
        (bubble) =>
          bubble.messageId === null || !persisted.has(bubble.messageId),
      );
      return shown.map((bubble, index) =>
        fromBubble(run, bubble, index === shown.length - 1),
      );
    });
    return [...history, ...live];
  }, [chat.messages, chat.liveRuns]);

  if (state === "checking" || state === "anonymous") {
    return <Placeholder>checking your session…</Placeholder>;
  }

  if (state === "unreachable") {
    return (
      <Placeholder>
        {sessionError?.message ?? "cannot reach the service"}
      </Placeholder>
    );
  }

  if (chat.missing) {
    return (
      <main className="mx-auto flex h-screen w-full max-w-3xl flex-col items-center justify-center gap-3 px-6">
        <p className="text-sm text-stone-600">
          this thread does not exist (deleted, or not yours)
        </p>
        <button
          type="button"
          // `/chat/new`, not `/chat`: the static parent wedges client transitions under
          // cacheComponents (see chat/page.tsx); the sentinel sibling is the reliable target.
          onClick={() => router.replace("/chat/new")}
          className="rounded-md border border-stone-300 px-3 py-1.5 text-xs text-stone-700 hover:bg-stone-100"
        >
          back to a new thread
        </button>
      </main>
    );
  }

  const running = chat.status === "streaming";
  const loaded = chat.thread;

  return (
    <main className="mx-auto flex h-screen w-full max-w-3xl flex-col">
      {/* `pl-14 md:pl-4`: room for the sidebar's fixed ☰ trigger on small screens, where
          the drawer (and its button) is the only way to reach the thread list. */}
      <header className="flex items-center justify-between border-b border-stone-200 py-3 pl-14 pr-4 md:pl-4">
        <div className="min-w-0">
          <p className="truncate text-sm font-medium">
            {loaded !== null
              ? threadLabel(loaded.id, loaded.title)
              : (user?.email ?? "signed in")}
          </p>
          <p className="truncate text-xs text-stone-500">
            {chat.loading
              ? "loading thread…"
              : loaded === null
                ? "a thread is created with your first message"
                : `thread ${loaded.id.slice(0, 8)} · ${loaded.model}`}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => {
              chat.reset();
              // `/chat/new`, not `/chat` — same reason as the dead-link button above.
              // Navigating remounts this panel with `threadId=null` (the sentinel page),
              // so the `reset()` above is belt-and-suspenders for the already-on-`new` case.
              if (threadId !== null) router.replace("/chat/new");
            }}
            className="rounded-md border border-stone-300 px-2 py-1 text-xs text-stone-700"
          >
            new thread
          </button>
          <button
            type="button"
            onClick={() =>
              // A failed sign-out is not silence-worthy: `signOut` rethrows anything that
              // is not "already gone", because a 500 means the server-side session is
              // probably still live — staying on this page and saying so beats showing a
              // login form over a working credential.
              void signOut()
                .then(() => router.replace("/login"))
                .catch((cause: unknown) =>
                  setHeaderError(
                    cause instanceof Error ? cause.message : "sign-out failed",
                  ),
                )
            }
            className="rounded-md border border-stone-300 px-2 py-1 text-xs text-stone-700"
          >
            sign out
          </button>
        </div>
      </header>

      <StatusLine
        error={chat.error}
        stream={chat.stream}
        extra={headerError}
        canRetry={threadId !== null || loaded !== null}
        onRetry={() => void chat.retry()}
      />

      <div className="flex-1 overflow-y-auto px-4 py-4">
        {chat.historyTruncated ? (
          // §7 pages forward only, so a capped walk holds the thread's earliest rows. Saying
          // "you are seeing the oldest part" beats rendering a conversation that merely looks
          // complete — the missing end is the part the user would notice.
          <p className="mb-3 text-xs text-amber-700">
            this thread is longer than the panel loads — showing its earliest
            messages only
          </p>
        ) : null}
        {chat.loading ? (
          <p className="text-sm text-stone-500">loading…</p>
        ) : rows.length === 0 ? (
          <p className="text-sm text-stone-500">
            Say something. The answer streams in as the model produces it.
          </p>
        ) : (
          <ul className="flex flex-col gap-3">
            {rows.map((row) => (
              <li key={row.key}>
                <MessageRow message={row} />
              </li>
            ))}
          </ul>
        )}
      </div>

      <Composer
        disabled={state !== "authenticated" || chat.loading}
        running={running}
        busy={chat.status === "sending" || chat.status === "cancelling"}
        onSubmit={(text) => void chat.send(text)}
        onStop={() => void chat.stop()}
      />
    </main>
  );
}

/** `extra` is the one error that is not the stream's (a failed sign-out): same strip,
 *  different source, and it must not be swallowed by the transcript. */
function StatusLine({
  error,
  stream,
  extra,
  canRetry,
  onRetry,
}: {
  error: string | null;
  stream: ReturnType<typeof useChat>["stream"];
  extra: string | null;
  canRetry: boolean;
  onRetry: () => void;
}) {
  // A notice is dismissed *by identity*, so the next distinct problem is shown again
  // without an effect resetting a flag: a panel that silences "stream dropped" must not
  // silence the next "the service is down" along with it.
  const [dismissed, setDismissed] = useState<string | null>(null);

  const notice =
    extra !== null
      ? extra
      : error !== null
        ? error
        : stream === "reconnecting"
          ? "stream dropped — reconnecting; the run is still going"
          : stream === "failed"
            ? "stream stopped before the run finished — the run keeps going; re-attach to catch up from the event log"
            : null;

  if (notice === null || notice === dismissed) return null;
  return (
    <div className="flex items-center justify-between gap-3 border-b border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-900">
      <span className="min-w-0 truncate">{notice}</span>
      <span className="flex shrink-0 items-center gap-3">
        {stream === "failed" && canRetry ? (
          <button type="button" onClick={onRetry} className="underline">
            re-attach
          </button>
        ) : null}
        <button
          type="button"
          className="underline"
          onClick={() => setDismissed(notice)}
        >
          dismiss
        </button>
      </span>
    </div>
  );
}

function Composer({
  disabled,
  running,
  busy,
  onSubmit,
  onStop,
}: {
  disabled: boolean;
  running: boolean;
  busy: boolean;
  onSubmit: (text: string) => void;
  onStop: () => void;
}) {
  const [text, setText] = useState("");
  const ref = useRef<HTMLTextAreaElement | null>(null);

  const submit = () => {
    const value = text.trim();
    if (value === "") return;
    onSubmit(value);
    setText("");
    ref.current?.focus();
  };

  return (
    <div className="border-t border-stone-200 px-4 py-3">
      <div className="flex items-end gap-2">
        <textarea
          ref={ref}
          rows={3}
          value={text}
          disabled={disabled}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => {
            // Enter sends, shift-Enter newline: the transcript is a chat and the rare case
            // (a multi-line paste) is the one with a modifier.
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              submit();
            }
          }}
          placeholder="message the agent"
          className="min-h-24 flex-1 resize-y rounded-md border border-stone-300 bg-white px-3 py-2 text-sm outline-none focus:border-stone-500 disabled:bg-stone-100"
        />
        <div className="flex flex-col gap-2">
          {running ? (
            <button
              type="button"
              onClick={onStop}
              disabled={busy}
              className="rounded-md border border-red-300 px-3 py-2 text-sm text-red-700 disabled:opacity-50"
            >
              stop
            </button>
          ) : null}
          <button
            type="button"
            onClick={submit}
            disabled={disabled || busy || text.trim() === ""}
            className="rounded-md bg-stone-900 px-3 py-2 text-sm font-medium text-white disabled:opacity-40"
          >
            {busy ? "…" : "send"}
          </button>
        </div>
      </div>
      <p className="mt-1 text-[11px] text-stone-400">
        enter sends · shift-enter newline · the run outlives this tab
      </p>
    </div>
  );
}

function Placeholder({ children }: { children: React.ReactNode }) {
  return (
    <main className="flex min-h-screen items-center justify-center px-6">
      <p className="text-sm text-stone-500">{children}</p>
    </main>
  );
}
