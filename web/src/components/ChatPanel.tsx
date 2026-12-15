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

import {
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { useRouter } from "next/navigation";

import { ApprovalTray } from "@/components/ApprovalCard";
import { MessageRow } from "@/components/MessageRow";
import { setActiveThread } from "@/lib/activeThread";
import {
  addChip,
  chipsFor,
  clearAttachDraft,
  getAttachDraft,
  patchChip,
  removeChip,
  subscribeAttachDraft,
} from "@/lib/attachDraft";
import { describe } from "@/lib/describe";
import {
  hiddenCount,
  knownRunIds,
  outcomesFor,
  pendingFor,
  type PendingCard,
} from "@/lib/interrupts";
import { submitsOnEnter } from "@/lib/keyedit";
import { isRunOver } from "@/lib/reduce";
import { buildTranscript } from "@/lib/transcript";
import { useChat } from "@/lib/useChat";
import type { SendOutcome } from "@/lib/useChat";
import { useInterrupts } from "@/lib/useInterrupts";
import { useSession } from "@/lib/useSession";
import type { AttachmentView, ResolveBody } from "@/types/generated/api";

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
  // boot on `threadId`). A thread created by the first send lands here — and not a
  // moment earlier: staging an attachment also births the thread (`useChat.upload`),
  // and navigating on *that* would remount the page mid-composition, dumping the
  // half-typed text and the composer's focus while the user is still attaching.
  // "Has at least one message row" is the honest predicate for "this conversation
  // has started"; a reload before then was already a bare `/chat` before this change.
  useEffect(() => {
    if (threadId === null && chat.thread !== null && chat.messages.length > 0) {
      router.replace(`/chat/${encodeURIComponent(chat.thread.id)}`);
    }
  }, [threadId, chat.thread, chat.messages.length, router]);

  // One card per user input, not one per persisted row: `buildTranscript` groups a run's
  // assistant/tool rows (and the live bubbles of the same run) into a single card and joins
  // each tool call with the answer stored on its own `role='tool'` row, so the transcript
  // does not re-flow when the terminal frame refetches history. The third argument is the
  // fold *including* delegated runs (T10.4a): a child's rows nest inside its parent's
  // `task` card instead of splitting the transcript, and its bubbles supply the content
  // while the child is still mid-run.
  const rows = useMemo(
    () => buildTranscript(chat.messages, chat.liveRuns, chat.foldedRuns),
    [chat.messages, chat.liveRuns, chat.foldedRuns],
  );

  // The waits this thread owns (T8.5). Two reads of the same queue exist by design — the
  // sidebar's badge and this tray each hold a `useInterrupts`, the same one-hook-per-consumer
  // stance T5.5 accepted for `useSession` rather than introducing a provider — and each
  // re-reads on `INTERRUPTS_CHANGED_EVENT`, which `useChat` fires when a stream carries an
  // `interrupt.*` frame.
  //
  // Which rows belong *here* is a set-membership test on run ids, not a guess: §7's queue
  // read is user-scoped with no thread filter, and a run belongs to exactly one thread.
  const interrupts = useInterrupts(state === "authenticated");
  const runIds = useMemo(
    () =>
      knownRunIds(
        chat.messages,
        chat.foldedRuns,
        chat.thread?.active_run?.id ?? null,
      ),
    [chat.foldedRuns, chat.messages, chat.thread],
  );
  const cards = useMemo(
    () => pendingFor(interrupts.state, runIds),
    [interrupts.state, runIds],
  );
  const hidden = hiddenCount(interrupts.state, runIds);
  const outcomes = outcomesFor(interrupts.state, runIds);
  // A run whose terminal frame landed: its wait can still be answered (the row outlives the
  // run — T8.3's documented zombie), and the card has to say that nothing will continue.
  const endedRuns = useMemo(
    () =>
      new Set(
        chat.foldedRuns.filter((run) => isRunOver(run)).map((run) => run.runId),
      ),
    [chat.foldedRuns],
  );

  const answer = (
    card: PendingCard,
    body: ResolveBody,
    token: string,
  ): void => {
    void interrupts.answer(card.interrupt, body, token).then((response) => {
      // `resumed` is the cross-restart case (T8.2): the run was rebuilt server-side, so
      // this tab's fold and history are behind it. Re-reading is what the terminal-frame
      // refetch would have done had we been watching.
      if (response !== null && response.delivered === "resumed") {
        void chat.retry();
      }
    });
  };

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
                  <MessageRow item={row} threadId={activeId} />
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      {/* The tray is *outside* the scroller on purpose: a wait that scrolls away with the
          transcript is a wait nobody answers, and its run is parked until it expires. */}
      <ApprovalTray
        cards={cards}
        hiddenCount={hidden}
        onRestoreAll={interrupts.restoreAll}
        outcomes={outcomes}
        onAcknowledge={interrupts.acknowledge}
        queueError={interrupts.state.error}
        onRetry={interrupts.refresh}
        sending={interrupts.state.sending}
        errors={interrupts.state.errors}
        now={interrupts.now}
        runs={chat.liveRuns}
        endedRuns={endedRuns}
        onAnswer={answer}
        onDismiss={interrupts.dismiss}
      />

      <div className="mx-auto w-full max-w-3xl">
        {/* NOT keyed by thread: the staged-chip tray lives in lib/attachDraft
            and is filtered by `conversationKey`, because on bare `/chat` the
            first upload births the thread and this very value flips
            mid-upload — a remount key here would drop the chips (and the
            half-typed text) of the conversation that is still the same one. */}
        <Composer
          disabled={state !== "authenticated" || chat.loading}
          running={running}
          busy={chat.status === "sending" || chat.status === "cancelling"}
          conversationKey={activeId}
          onUpload={chat.upload}
          onSubmit={async (text, attachmentIds) => {
            // A send is a deliberate act: pin to the bottom so the user's own message
            // (and the answer that follows) is what they see, even if they had scrolled up.
            pinnedRef.current = true;
            return await chat.send(text, attachmentIds);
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

/** One file the composer has staged (or is staging) for the next send. The
 *  chip's lifecycle is uploading → ready | error; an errored chip *blocks* the
 *  send until removed — silently sending the message without it would deliver
 *  a turn the user did not compose (they picked three files, not two). */
function Composer({
  disabled,
  running,
  busy,
  conversationKey,
  onUpload,
  onSubmit,
  onStop,
}: {
  disabled: boolean;
  running: boolean;
  busy: boolean;
  /** The thread this composer sends to (`null` on bare `/chat`) — the scope
   *  the staged-attachment tray is filtered by. NOT a remount key: the tray
   *  lives in `lib/attachDraft` precisely because this value flips mid-upload
   *  when staging on a bare `/chat` births the thread. */
  conversationKey: string | null;
  onUpload: (
    file: File,
    onProgress?: (fraction: number) => void,
  ) => Promise<AttachmentView>;
  onSubmit: (text: string, attachmentIds: string[]) => Promise<SendOutcome>;
  onStop: () => void;
}) {
  const [text, setText] = useState("");
  // The chips live outside React state (module store) so the thread-birth
  // transition — active id flip *and* the route's `/chat` → `/chat/<id>`
  // replace, either of which can remount this component mid-upload — cannot
  // drop them, and the in-flight XHR's callbacks keep a live target.
  const draft = useSyncExternalStore(
    subscribeAttachDraft,
    getAttachDraft,
    getAttachDraft,
  );
  const chips = chipsFor(draft, conversationKey);
  const ref = useRef<HTMLTextAreaElement | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);
  /** True between `compositionstart` and `compositionend`, i.e. while an IME is holding the
   *  keystrokes (pinyin not yet chosen). Enter belongs to the editor in that window — see
   *  `lib/keyedit.ts` for why the event's own flags are not enough on their own. */
  const composing = useRef(false);

  const uploading = chips.some((chip) => chip.status === "uploading");
  const hasFailed = chips.some((chip) => chip.status === "error");
  // A steering note carries no attachments (§7), so the whole attach surface
  // hides while a run is live rather than staging files it cannot send.
  const canAttach = !disabled && !running;

  const addFiles = (files: FileList | File[]) => {
    for (const file of Array.from(files)) {
      const key = `${file.name}:${file.size}:${Date.now()}:${Math.random()
        .toString(36)
        .slice(2, 8)}`;
      addChip(conversationKey, {
        key,
        name: file.name === "" ? "file" : file.name,
        size: file.size,
        status: "uploading",
        progress: 0,
        attachmentId: null,
        error: null,
      });
      // Callbacks target the store, not this component: they must survive the
      // remount that the bare-`/chat` thread birth triggers mid-upload.
      onUpload(file, (fraction) => patchChip(key, { progress: fraction })).then(
        (view) =>
          patchChip(key, {
            status: "ready",
            progress: 1,
            attachmentId: view.attachment_id,
          }),
        (cause: unknown) =>
          patchChip(key, { status: "error", error: describe(cause) }),
      );
    }
  };

  const submit = () => {
    const value = text.trim();
    // The two gates beyond "empty draft": a send mid-upload would race its own
    // attachments, and a failed chip must be removed (or retried by re-picking
    // the file) — not quietly left out of the turn.
    if (value === "" || uploading || hasFailed) return;
    const ids = chips
      .filter((chip) => chip.status === "ready" && chip.attachmentId !== null)
      .map((chip) => chip.attachmentId as string);
    // The draft is cleared only once the service has the sentence. Before T8.6 a refused send
    // (a 409, a dropped connection) still emptied the box, so the words the user typed were
    // lost while the error strip described a problem they could not act on any more. Chips
    // follow the same rule: their staged rows are consumed by the accepted send
    // (a replay of a failed one would 400 on `attachment_consumed`), so they
    // survive exactly as long as the text does.
    const owner = draft.owner;
    void onSubmit(value, ids).then((outcome) => {
      if (outcome === "failed" || outcome === "dropped") return;
      setText("");
      clearAttachDraft(owner);
      ref.current?.focus();
    });
  };

  return (
    <div className="px-4 pb-3 pt-2">
      {/* The buttons live *inside* the input card (bottom-right) rather than beside it.
          The textarea is a FIXED two-line height (`h-14`, `overflow-y-auto`): text beyond
          two lines scrolls *within* the box rather than growing it, so the composer never
          pushes the transcript. `pr-20` reserves horizontal room so a line never runs
          under the buttons. Enter sends (the common path); the button is the mouse
          affordance for the same action. No top separator — the card's own border is
          enough, and the transcript above already reads as a distinct region.
          The card doubles as the drop target (T14.8): dragging a file over it highlights
          the border, dropping stages exactly what the 📎 button would have. */}
      <div
        className="relative rounded-md border border-stone-300 bg-white focus-within:border-stone-500"
        onDragOver={
          canAttach
            ? (event) => {
                event.preventDefault();
                event.currentTarget.classList.add("border-stone-500");
              }
            : undefined
        }
        onDragLeave={
          canAttach
            ? (event) =>
                event.currentTarget.classList.remove("border-stone-500")
            : undefined
        }
        onDrop={
          canAttach
            ? (event) => {
                event.preventDefault();
                event.currentTarget.classList.remove("border-stone-500");
                if (event.dataTransfer?.files?.length) {
                  addFiles(event.dataTransfer.files);
                }
              }
            : undefined
        }
      >
        {chips.length > 0 ? (
          <div className="flex flex-wrap gap-1.5 border-b border-stone-200 px-3 py-2">
            {chips.map((chip) => (
              <span
                key={chip.key}
                className={
                  "inline-flex max-w-full items-center gap-1.5 rounded-md border px-2 py-1 text-[11px] " +
                  (chip.status === "error"
                    ? "border-red-300 bg-red-50 text-red-700"
                    : chip.status === "ready"
                      ? "border-stone-300 bg-stone-50 text-stone-700"
                      : "border-stone-200 bg-white text-stone-500")
                }
                title={chip.error ?? undefined}
              >
                <span className="truncate">{chip.name}</span>
                {chip.status === "uploading" ? (
                  <span className="tabular-nums">
                    {Math.round(chip.progress * 100)}%
                  </span>
                ) : chip.status === "error" ? (
                  <span>failed</span>
                ) : (
                  <span aria-hidden>✓</span>
                )}
                <button
                  type="button"
                  aria-label={`remove ${chip.name}`}
                  className="text-stone-400 hover:text-stone-700"
                  onClick={() => removeChip(chip.key)}
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        ) : null}
        <input
          ref={fileRef}
          type="file"
          multiple
          className="hidden"
          onChange={(event) => {
            if (event.target.files?.length) addFiles(event.target.files);
            // Reset so picking the same file twice in a row still fires change.
            event.target.value = "";
          }}
        />
        <textarea
          ref={ref}
          rows={2}
          value={text}
          disabled={disabled}
          onChange={(event) => setText(event.target.value)}
          onCompositionStart={() => {
            composing.current = true;
          }}
          onCompositionEnd={() => {
            composing.current = false;
          }}
          onBlur={() => {
            // The safety valve: an engine that ends a composition without telling us (a
            // switch of focus, a killed candidate window) must not leave Enter permanently
            // dead.
            composing.current = false;
          }}
          onKeyDown={(event) => {
            // Enter sends, shift-Enter newline: the transcript is a chat and the rare case
            // (a multi-line paste) is the one with a modifier. While an IME is composing,
            // Enter is the candidate-commit key and belongs to the editor, not to send.
            if (
              submitsOnEnter(
                {
                  key: event.key,
                  shiftKey: event.shiftKey,
                  isComposing: event.nativeEvent.isComposing,
                  // Deprecated on purpose: 229 ("Process") is only ever reported here, and it
                  // is the one witness some engines offer instead of `isComposing`.
                  keyCode: event.keyCode,
                },
                composing.current,
              )
            ) {
              event.preventDefault();
              submit();
            }
          }}
          placeholder={
            running
              ? "add a note — the agent reads it at its next turn"
              : "message the agent"
          }
          className="block h-14 w-full resize-none overflow-y-auto rounded-md bg-transparent px-3 py-2 pr-20 text-sm leading-relaxed outline-none disabled:bg-stone-100"
        />
        <div className="absolute bottom-1.5 right-1.5 flex items-center gap-2">
          {canAttach ? (
            <button
              type="button"
              aria-label="attach files"
              title="attach files (images ride the model's vision when the deployment enables it)"
              onClick={() => fileRef.current?.click()}
              className="rounded-md border border-stone-300 bg-white px-2 py-1 text-xs text-stone-600 hover:border-stone-500"
            >
              📎
            </button>
          ) : null}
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
            disabled={
              disabled || busy || uploading || hasFailed || text.trim() === ""
            }
            className="rounded-md bg-stone-900 px-2.5 py-1 text-xs font-medium text-white disabled:opacity-40"
          >
            {busy ? "…" : running ? "add note" : "send"}
          </button>
        </div>
      </div>
      <p className="mt-1 text-[11px] text-stone-400">
        {uploading
          ? "uploading attachments — send waits for them"
          : hasFailed
            ? "an attachment failed — remove it (×) or pick the file again"
            : running
              ? "enter adds a note to the running turn · stop ends it · the run outlives this tab"
              : "enter sends · shift-enter newline · drop files to attach · the run outlives this tab"}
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
