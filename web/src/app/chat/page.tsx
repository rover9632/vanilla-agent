"use client";

/**
 * `/chat` — the streaming panel (docs/plan.md T5.4's end-to-end goal).
 *
 * The composition is the interesting part, and it is all §7's:
 *
 * - **This page is the transcript, not the run.** `POST /messages` answers 202 with a
 *   `run_id` and nothing else; the answer arrives on the stream, and the persisted rows
 *   arrive from history once the run reaches its terminal frame. So the panel holds both
 *   and dedupes on message id — see `useChat`.
 * - **Send is not blocked by a live run.** §7's per-thread concurrency guard answers 409 if
 *   a second message is submitted while one run is active, and that is what the panel shows;
 *   the input stays usable because the user may want to read the streamed answer while
 *   typing the next thing. (T8.6's `/steer` is what turns this into real guidance.)
 * - **A dropped stream is not a dropped run.** §7's 断开 ≠ 取消: if the socket fails the
 *   panel says "stream dropped, the run is still going" and keeps the transcript, rather
 *   than showing a dead conversation. `reconnecting` is the transport's own status.
 *
 * What is deliberately missing: a thread list, markdown/code rendering, capabilities and the
 * register page. Those are T5.5; this milestone is the pipeline.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";

import { MessageRow, fromBubble, fromHistory } from "@/components/MessageRow";
import { useChat } from "@/lib/useChat";
import { useSession } from "@/lib/useSession";

export default function ChatPage() {
  const router = useRouter();
  const { state, user, error: sessionError, signOut } = useSession();
  const chat = useChat(state === "authenticated");
  const [headerError, setHeaderError] = useState<string | null>(null);

  useEffect(() => {
    if (state === "anonymous") router.replace("/login");
  }, [state, router]);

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

  const running = chat.status === "streaming";

  return (
    <main className="mx-auto flex h-screen w-full max-w-3xl flex-col">
      <header className="flex items-center justify-between border-b border-stone-200 px-4 py-3">
        <div className="min-w-0">
          <p className="truncate text-sm font-medium">
            {user?.email ?? "signed in"}
          </p>
          <p className="truncate text-xs text-stone-500">
            {chat.thread === null
              ? "a thread is created with your first message"
              : `thread ${chat.thread.id.slice(0, 8)} · ${chat.thread.model}`}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={chat.reset}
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

      <StatusLine chat={chat} extra={headerError} />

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
        {rows.length === 0 ? (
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
        disabled={state !== "authenticated"}
        running={running}
        busy={chat.status === "sending" || chat.status === "cancelling"}
        onSubmit={(text) => chat.send(text)}
        onStop={() => void chat.stop()}
      />
    </main>
  );
}

/**
 * Transport state, shown as itself.
 *
 * `reconnecting` and `offline` are separated because they want different actions: one is a
 * transient drop that resolves by itself (the reader resumes at its cursor and the reducer
 * swallows the replay), the other exhausted its retries and needs the user to know the
 * answer they are waiting for is not coming unless they reload.
 */
/** `extra` is the one error that is not the stream's (a failed sign-out): same strip,
 *  different source, and it must not be swallowed by the transcript. */
function StatusLine({
  chat,
  extra,
}: {
  chat: ReturnType<typeof useChat>;
  extra: string | null;
}) {
  // A notice is dismissed *by identity*, so the next distinct problem is shown again
  // without an effect resetting a flag: a panel that silences "stream dropped" must not
  // silence the next "the service is down" along with it.
  const [dismissed, setDismissed] = useState<string | null>(null);

  const notice =
    extra !== null
      ? extra
      : chat.error !== null
        ? chat.error
        : chat.stream === "reconnecting"
          ? "stream dropped — reconnecting; the run is still going"
          : chat.stream === "failed"
            ? "stream stopped before the run finished — reload to catch up from the event log"
            : null;

  if (notice === null || notice === dismissed) return null;
  return (
    <div className="flex items-center justify-between gap-3 border-b border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-900">
      <span>{notice}</span>
      <button
        type="button"
        className="underline"
        onClick={() => setDismissed(notice)}
      >
        dismiss
      </button>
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

  const submit = useCallback(() => {
    const value = text.trim();
    if (value === "") return;
    onSubmit(value);
    setText("");
    ref.current?.focus();
  }, [onSubmit, text]);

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
