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
import { useChat } from "@/lib/useChat";
import { useSession } from "@/lib/useSession";

export function ChatPanel({ threadId }: { threadId: string | null }) {
  const router = useRouter();
  // No `user`/`signOut` here: the panel is pure transcript. The sidebar owns identity,
  // the "New chat" affordance, and sign-out (a failed sign-out surfaces there).
  const { state, error: sessionError } = useSession();
  const chat = useChat(state === "authenticated", threadId);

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

  // Auto-scroll to the newest content. `rows` changes on every streamed delta (the
  // last bubble's text grows) and on every persisted row, so following it is what
  // keeps the live answer in view without a timer.
  //
  // But "always slam to the bottom" is wrong the moment the reader scrolls up to
  // re-read something — the stream would keep yanking them back. So we track whether
  // the viewport is *pinned near the bottom* and only follow while it is. Sending a
  // message and switching threads re-pin unconditionally: those are deliberate acts
  // whose newest content the reader wants to see.
  const scrollerRef = useRef<HTMLDivElement | null>(null);
  const pinnedRef = useRef(true);

  const onScroll = () => {
    const el = scrollerRef.current;
    if (el === null) return;
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
    pinnedRef.current = distance < 80;
  };

  useEffect(() => {
    const el = scrollerRef.current;
    if (el !== null && pinnedRef.current) el.scrollTop = el.scrollHeight;
  }, [rows]);

  // A thread switch: show its latest, regardless of where the previous one was left.
  useEffect(() => {
    pinnedRef.current = true;
    const el = scrollerRef.current;
    if (el !== null) el.scrollTop = el.scrollHeight;
  }, [threadId]);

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

  return (
    // `pt-12 md:pt-0`: below the sidebar's fixed ☰ trigger on small screens (the drawer
    // is the only way to reach the list there, so its button floats over the panel top).
    // On `md+` the rail is static and the ☰ is gone, so no reserved space.
    //
    // `main` is full-width on purpose: the transcript scroller must reach the page's
    // right edge so its scrollbar sits there, not beside the centered messages. The
    // column width (`max-w-3xl`) is applied to the *inner* container of both the scroll
    // region and the composer, so content stays centered while the gutter is the gutter.
    <main className="flex h-screen w-full flex-col pt-12 md:pt-0">
      <StatusLine
        error={chat.error}
        stream={chat.stream}
        canRetry={threadId !== null || chat.thread !== null}
        onRetry={() => void chat.retry()}
      />

      {/* `min-h-0` is what lets a flex child scroll instead of growing past the viewport. */}
      <div
        ref={scrollerRef}
        onScroll={onScroll}
        className="min-h-0 flex-1 overflow-y-auto"
      >
        <div className="mx-auto w-full max-w-3xl px-4 py-4">
          {chat.historyTruncated ? (
            // §7 pages forward only, so a capped walk holds the thread's earliest rows.
            // Saying "you are seeing the oldest part" beats rendering a conversation that
            // merely looks complete — the missing end is the part the user would notice.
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
      </div>

      <div className="mx-auto w-full max-w-3xl">
        <Composer
          disabled={state !== "authenticated" || chat.loading}
          running={running}
          busy={chat.status === "sending" || chat.status === "cancelling"}
          onSubmit={(text) => {
            // A send is a deliberate act: pin to the bottom so the user's own message
            // (and the answer that follows) is what they see, even if they had scrolled up.
            pinnedRef.current = true;
            void chat.send(text);
          }}
          onStop={() => void chat.stop()}
        />
      </div>
    </main>
  );
}

function StatusLine({
  error,
  stream,
  canRetry,
  onRetry,
}: {
  error: string | null;
  stream: ReturnType<typeof useChat>["stream"];
  canRetry: boolean;
  onRetry: () => void;
}) {
  // A notice is dismissed *by identity*, so the next distinct problem is shown again
  // without an effect resetting a flag: a panel that silences "stream dropped" must not
  // silence the next "the service is down" along with it.
  const [dismissed, setDismissed] = useState<string | null>(null);

  const notice =
    error !== null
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
    <div className="px-4 pb-3 pt-2">
      {/* The buttons live *inside* the input card (bottom-right) rather than beside it.
          The textarea is a FIXED two-line height (`h-14`, `overflow-y-auto`): text beyond
          two lines scrolls *within* the box rather than growing it, so the composer never
          pushes the transcript. `pr-20` reserves horizontal room so a line never runs
          under the buttons. Enter sends (the common path); the button is the mouse
          affordance for the same action. No top separator — the card's own border is
          enough, and the transcript above already reads as a distinct region. */}
      <div className="relative rounded-md border border-stone-300 bg-white focus-within:border-stone-500">
        <textarea
          ref={ref}
          rows={2}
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
          className="block h-14 w-full resize-none overflow-y-auto rounded-md bg-transparent px-3 py-2 pr-20 text-sm leading-relaxed outline-none disabled:bg-stone-100"
        />
        <div className="absolute bottom-1.5 right-1.5 flex items-center gap-2">
          {running ? (
            <button
              type="button"
              onClick={onStop}
              disabled={busy}
              className="rounded-md border border-red-300 bg-white px-2.5 py-1 text-xs text-red-700 disabled:opacity-50"
            >
              stop
            </button>
          ) : null}
          <button
            type="button"
            onClick={submit}
            disabled={disabled || busy || text.trim() === ""}
            className="rounded-md bg-stone-900 px-2.5 py-1 text-xs font-medium text-white disabled:opacity-40"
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
