/**
 * Thread display titles (T5.5's 标题, frontend-only by decision).
 *
 * §7's wire has no rename route: `POST /threads` takes a `title` at creation and
 * nothing ever writes it after that (the repo has `ThreadRepo.update(title=…)` for
 * `last_run_id` bookkeeping, but no HTTP surface exposes it). So a thread whose
 * `title` is null has no server-side name to discover, and the honest options are
 * "invent one here" or "show a blank". A sidebar of blanks is not a thread list —
 * hence the derivation: **the first user message, excerpted**, computed client-side.
 *
 * Three rules make that defensible:
 *
 * 1. **`thread.title` always wins.** If the server ever names a thread, the client
 *    stops second-guessing it. Nothing here is sent back to the service; the
 *    derivation is a display label, not a write.
 * 2. **The cache is in-memory and dies with the tab** (module scope, like T5.4's
 *    `sessionStorage` choice for the open thread): a derived title is a rendering
 *    of the first message, which any visitor of this account can re-derive, so
 *    persistence would buy nothing and cross-tab sharing is a privacy downgrade
 *    on a shared browser.
 * 3. **Filling the cache is best-effort.** One small page read per unnamed thread,
 *    bounded concurrency, errors swallowed into the fallback label. A thread whose
 *    first message failed to load reads "new thread" — stale-but-honest beats a
 *    spinner that never ends.
 */

import { listMessages } from "@/lib/api";
import { stripTimeSuffix } from "@/lib/time";
import type {
  MessagePage,
  MessageView,
  ThreadView,
} from "@/types/generated/api";

/** The label when a thread has neither a stored title nor a derivable first message. */
export const UNTITLED_LABEL = "new thread";

/** Slice length for the excerpt. Titles truncate at a word boundary below this. */
export const TITLE_EXCERPT_CHARS = 80;

/** How many of a thread's oldest rows the filler reads looking for the first user
 *  message. 5 is one index dive for a normal thread (row 1 is the user message) and
 *  still tolerates a thread whose first rows are system/tool bookkeeping. */
const TITLE_FETCH_LIMIT = 5;

/** The first user message's text, or null. `parts` payloads are `unknown`-typed at the
 *  wire level (T5.3), so the text parts are narrowed the same way `MessageRow` does. */
export function firstUserText(messages: MessageView[]): string | null {
  for (const message of messages) {
    if (message.role !== "user") continue;
    const text = message.parts
      .filter((part) => part.type === "text")
      .map((part) =>
        typeof part.payload["text"] === "string"
          ? (part.payload["text"] as string)
          : "",
      )
      .join("");
    // A title is the user's sentence, not the wall-clock line the assembly
    // appends to every user row — strip it here too, or a short first message
    // becomes "hi [Current time: …]" in the sidebar.
    const trimmed = stripTimeSuffix(text).text.trim();
    if (trimmed !== "") return trimmed;
  }
  return null;
}

/** Collapse whitespace and truncate at a word boundary. Deliberately not "the first
 *  80 characters": a title ending mid-word (`…the impl`) reads as a bug, and markdown
 *  syntax from the message (`#`, backticks) has no business in a one-line label. */
export function deriveTitle(
  text: string,
  max: number = TITLE_EXCERPT_CHARS,
): string {
  const collapsed = text
    .replace(/[#`*_>]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  if (collapsed === "") return "";
  if (collapsed.length <= max) return collapsed;
  const cut = collapsed.slice(0, max);
  const space = cut.lastIndexOf(" ");
  // Only respect the word boundary when a real break exists in the back half;
  // a 200-char URL truncates mid-token with or without this rule.
  const body = space > max / 2 ? cut.slice(0, space) : cut;
  return `${body.trimEnd()}…`;
}

// —— the in-memory derived-title cache ————————————————————————————————

const cache = new Map<string, string>();

/** Derive from the first message text and store it. Returns the derived title (""
 *  when the text derives to nothing — an all-markdown input is not a label). */
export function seedDerivedTitle(
  threadId: string,
  text: string | null,
): string {
  const title = text === null ? "" : deriveTitle(text);
  if (title !== "") cache.set(threadId, title);
  return title;
}

export function peekDerivedTitle(threadId: string): string | null {
  return cache.get(threadId) ?? null;
}

/** Test seam: the cache is module state, and a test that asserts on fallback labels
 *  must not inherit another test's seeds. */
export function resetTitleCache(): void {
  cache.clear();
  inflight.clear();
}

/** Threads still being named, so a `refresh()` landing while the first fill is in
 *  flight does not double-fetch the same page. */
const inflight = new Set<string>();

/**
 * The one label any list/panel renders: server title, else derived, else fallback.
 * Kept as a function rather than inlined so sidebar, panel header, and the 404 strip
 * cannot drift into three different empties.
 */
export function threadLabel(threadId: string, title: string | null): string {
  const stored = (title ?? "").trim();
  if (stored !== "") return stored;
  return peekDerivedTitle(threadId) ?? UNTITLED_LABEL;
}

export interface FillOptions {
  /** Injection seam (same reasoning as `requestJson`'s `fetchImpl`): the filler's
   *  interesting cases — already named, already cached, failing read — are tested
   *  without a server. */
  fetchPage?: (threadId: string) => Promise<MessagePage>;
  concurrency?: number;
  signal?: AbortSignal;
}

/**
 * Fill the cache for every unnamed, uncached thread in `threads`.
 *
 * Returns how many titles were newly derived (the sidebar re-renders on that number;
 * a fill that changed nothing must not churn the list). Failures are swallowed per
 * thread by design — see the module header's rule 3.
 */
export async function fillDerivedTitles(
  threads: ThreadView[],
  options: FillOptions = {},
): Promise<number> {
  const fetchPage =
    options.fetchPage ??
    ((threadId: string) =>
      listMessages(threadId, { after_seq: 0, limit: TITLE_FETCH_LIMIT }));
  const limit = Math.max(1, options.concurrency ?? 3);
  const pending = threads.filter(
    (thread) =>
      (thread.title ?? "").trim() === "" &&
      peekDerivedTitle(thread.id) === null &&
      !inflight.has(thread.id),
  );
  if (pending.length === 0) return 0;

  let seeded = 0;
  let next = 0;
  // A function rather than an inline `options.signal?.aborted === true` check: the
  // `await`s below interleave real aborts with TS's property narrowing, which insists
  // the flag is still `false | undefined` after the loop-head check. Re-reading it
  // through a call is what a mutable host flag actually needs.
  const aborted = () => options.signal?.aborted === true;
  const worker = async (): Promise<void> => {
    while (next < pending.length) {
      if (aborted()) return;
      const thread = pending[next];
      next += 1;
      inflight.add(thread.id);
      try {
        const page = await fetchPage(thread.id);
        // A stored title may have appeared while this fetch was in flight (the list
        // refreshed with a server-named row); `threadLabel` prefers the server either
        // way, so the extra cache entry is harmless, but seeding it is not needed.
        if (!aborted()) {
          seedDerivedTitle(thread.id, firstUserText(page.messages));
          seeded += 1;
        }
      } catch {
        // No signal: the label falls back. With signal: the walk is over.
        if (aborted()) return;
      } finally {
        inflight.delete(thread.id);
      }
    }
  };
  await Promise.all(
    Array.from({ length: Math.min(limit, pending.length) }, () => worker()),
  );
  return seeded;
}
