/**
 * The SSE reader for `GET /threads/{id}/stream` (§7, docs/plan.md T5.4).
 *
 * Hand-rolled rather than `EventSource`, for the reason ADR-013 records: the resume
 * position has to be *ours* to choose (`?after=` outranks `Last-Event-ID`, §7), and the
 * stream has to ride the same `fetch` stack that carries the session cookie. What we
 * still owe the wire format is full compliance, so this file has two halves with
 * different jobs:
 *
 * - `SseDecoder` — the spec's parsing state machine (CR / LF / CRLF, multi-line
 *   `data:`, one leading space after the colon is not data, `:` lines are comments, an
 *   `id` containing NUL is ignored). Pure and synchronous, which is what makes the
 *   awkward cases testable without a socket: a frame split across chunks, three frames
 *   in one chunk, a ping between them.
 * - `openEventStream` — the transport: `fetch` + `ReadableStream`, cursor bookkeeping,
 *   reconnect on the server's `retry:` with exponential backoff, and a stall detector
 *   for a socket an idle proxy has quietly killed.
 *
 * What this layer does **not** do is decide what an event means. Duplicate delivery is
 * unavoidable here — a reconnect after the server committed rows we already read
 * replays them — and §12 puts the dedupe in the reducer on `(run_id, seq)`. This
 * layer's half of that bargain: hand every parsed frame up exactly once, and never
 * advance the cursor past a frame whose row does not exist.
 */

import { API_PREFIX } from "@/lib/api";
import type { Event } from "@/types/generated/api";

/** `app/agent/sse.py`'s `DEFAULT_RETRY_MS` — the stream's own `retry:` frame wins. */
export const DEFAULT_RETRY_MS = 3000;

/**
 * §7's 15s `: ping`, times three. A connection that has produced no *bytes* for this
 * long is dead even though the socket says otherwise; reconnecting is safe precisely
 * because frames are replayed from `event_log` (T5.1), not lost with the socket.
 * Deliberately generous — a merely quiet stream is not a broken one, and a needless
 * reconnect costs a full replay from the cursor.
 */
export const DEFAULT_STALL_MS = 45_000;

/** Backoff ceiling: past this, a reconnect loop is a self-inflicted flood. */
export const MAX_RETRY_MS = 30_000;

/** Reconnect attempts after the first connection before the reader gives up. Reset on
 *  any successful frame, so one stall does not spend the whole budget. */
export const MAX_RECONNECTS = 10;

/** §4's terminal vocabulary — the states a run can never leave. */
const TERMINAL_EVENTS: ReadonlySet<string> = new Set([
  "run.finished",
  "run.failed",
  "run.cancelled",
]);

/** `app/agent/sse.py`'s `STREAM_END_EVENTS`: `run.finished` is the last frame of its
 *  run, but a failed/cancelled run is followed by an `error` frame carrying the why —
 *  the reader must stop at the terminal event for the first and wait for `error` past
 *  the second. (Both halves of this used to be just `isTerminalEvent`, which hung the
 *  reader up on the reason — the §7 rule the server already implements and T10.3's
 *  delegation frames made observable.) */
const STREAM_END_EVENTS: ReadonlySet<string> = new Set(["run.finished"]);

export function isTerminalEvent(type: string): boolean {
  return TERMINAL_EVENTS.has(type);
}

/** One SSE message as the spec defines it, before we pretend it is an `Event`. */
export interface SseMessage {
  /** The sticky last event id (§7: it is `event_log.id`). Sticky in the spec's sense —
   *  a frame with no `id:` inherits the previous one — so non-null does not by itself
   *  mean "this frame is a durable row". A `: ping` never has one. */
  id: string | null;
  event: string | null;
  data: string;
  /** True for a comment-only frame: liveness, not a fact. */
  comment: boolean;
}

/**
 * Index of the first LF or CR, or -1.
 *
 * A CR at the very end is *not* reported: it may be the first half of a CRLF whose
 * second half is in the next chunk, and treating it as a terminator twice in a row is an
 * infinite loop in `push` (the buffer keeps the CR, the same index comes back forever).
 */
function findLineBreak(text: string): number {
  const limit = text.endsWith("\r") ? text.length - 1 : text.length;
  for (let i = 0; i < limit; i += 1) {
    const ch = text[i];
    if (ch === "\n" || ch === "\r") return i;
  }
  return -1;
}

/**
 * Split the buffer at `breakAt`: consume the terminator (one CR, one LF, or the CRLF pair).
 *
 * Only ever called with an index `findLineBreak` reported, and that is what makes the CRLF
 * case decidable here: a CR at the end of the buffer is never reported in the first place, so
 * a CR seen here is either followed by its LF or by real content. Getting it wrong turns every
 * CRLF split across two network reads into a phantom blank line — which in this protocol means
 * a frame boundary that was never written.
 */
function takeLine(
  text: string,
  breakAt: number,
): { line: string; next: string } {
  const isCrlf = text[breakAt] === "\r" && text[breakAt + 1] === "\n";
  return {
    line: text.slice(0, breakAt),
    next: text.slice(breakAt + (isCrlf ? 2 : 1)),
  };
}

/**
 * The WHATWG event-stream state machine, fed decoded text one chunk at a time.
 *
 * `push` returns the frames that *became complete* — a field line is not a frame, only
 * the blank line dispatches. `end` flushes a frame the server never terminated:
 * tolerating that is the difference between losing the last event of a run and showing
 * it, and the last event of a run is the one the panel is waiting for.
 */
export class SseDecoder {
  private buffer = "";
  private dataParts: string[] = [];
  private eventType: string | null = null;
  private lastEventId: string | null = null;
  private lastRetryMs: number | null = null;
  private sawComment = false;

  push(chunk: string): SseMessage[] {
    this.buffer += chunk;
    const frames: SseMessage[] = [];
    let index = findLineBreak(this.buffer);
    while (index !== -1) {
      const { line, next } = takeLine(this.buffer, index);
      this.buffer = next;
      const frame = this.consume(line);
      if (frame !== null) frames.push(frame);
      index = findLineBreak(this.buffer);
    }
    return frames;
  }

  end(): SseMessage[] {
    const frames: SseMessage[] = [];
    if (this.buffer !== "") {
      // A final line with no terminator is still a field of the open frame.
      const line = this.buffer;
      this.buffer = "";
      const frame = this.consume(line);
      if (frame !== null) frames.push(frame);
    }
    const flushed = this.dispatch();
    if (flushed !== null) frames.push(flushed);
    return frames;
  }

  /** The sticky last event id — the resume position this decoder has reached. */
  get cursor(): string | null {
    return this.lastEventId;
  }

  /**
   * The stream's `retry:` advice, in ms — connection state, not an event.
   *
   * Sticky and *not* part of a dispatched frame, because the spec does not dispatch a
   * `retry:` line at all: `sse.py` writes it as a frame of its own (`retry: 3000\n\n`),
   * which carries no `data:` and would otherwise be parsed and thrown away. That frame is
   * the only place the server's reconnect advice appears, so this getter is how it
   * survives to the backoff calculation.
   */
  get retryMs(): number | null {
    return this.lastRetryMs;
  }

  private consume(line: string): SseMessage | null {
    if (line === "") return this.dispatch();
    if (line.startsWith(":")) {
      this.sawComment = true;
      return null;
    }
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);

    switch (field) {
      case "data":
        this.dataParts.push(value);
        return null;
      case "event":
        this.eventType = value;
        return null;
      case "id":
        // Spec: an id containing NUL is ignored. Our server never writes one, so this
        // only ever rejects a foreign value that must not become a replay position.
        if (!value.includes("\0")) this.lastEventId = value;
        return null;
      case "retry":
        if (/^[0-9]+$/.test(value)) {
          const ms = Number(value);
          if (Number.isSafeInteger(ms)) this.lastRetryMs = ms;
        }
        return null;
      default:
        // Unknown field, ignored per the spec: adding one to the encoder must not
        // break a client built before it existed.
        return null;
    }
  }

  private dispatch(): SseMessage | null {
    const data = this.dataParts.join("\n");
    const comment = this.sawComment && this.dataParts.length === 0;
    const message: SseMessage = {
      id: this.lastEventId,
      event: this.eventType,
      data,
      comment,
    };
    this.dataParts = [];
    this.eventType = null;
    this.sawComment = false;
    // An empty data buffer dispatches nothing (spec) — except a comment frame, which is
    // reported because "this connection is alive" is the one fact a caller needs in
    // order not to reconnect. §7's `: ping` is exactly that frame.
    if (data === "" && !comment) return null;
    return message;
  }
}

/** A frame that arrived but is not a §4 envelope. */
export interface ProtocolIssue {
  reason: "not_json" | "not_an_event" | "unknown_version";
  raw: string;
  id: string | null;
}

export type StreamStatus = "open" | "reconnecting" | "closed" | "failed";

export type FetchLike = (
  input: string,
  init?: RequestInit,
) => Promise<Response>;

export interface EventStreamOptions {
  threadId: string;
  /** Bind the stream to one run (§7): the server closes it once that run is over.
   *  Without it the stream is the thread's and stays open across runs. */
  runId?: string;
  /** Where to resume from; `0`/absent means "from the start of the thread". */
  after?: number;
  onEvent: (event: Event) => void;
  /** Lifecycle, including why a stream stopped; `failed` carries the cause. */
  onStatus?: (status: StreamStatus, cause?: unknown) => void;
  onProtocolIssue?: (issue: ProtocolIssue) => void;
  fetchImpl?: FetchLike;
  /** Injectable so the reconnect path is testable without real waiting. */
  sleep?: (ms: number, signal: AbortSignal) => Promise<void>;
  /** Injectable stall timer: tests assert the reconnect without burning 45 seconds. */
  armStall?: (fire: () => void, ms: number) => () => void;
  stallMs?: number;
  maxReconnects?: number;
  signal?: AbortSignal;
}

export interface EventStreamHandle {
  /** Resolves when the reader stops, however it stopped. */
  done: Promise<void>;
  close(): void;
  /** Resume position: the highest durable `event_log.id` this reader has parsed. */
  cursor(): number;
  /** True once a terminal event has been parsed. */
  sawTerminal(): boolean;
}

/** §7's stream path for a thread (`run_id`/`after` are query parameters). */
export function streamPath(threadId: string): string {
  return `${API_PREFIX}/threads/${encodeURIComponent(threadId)}/stream`;
}

/**
 * Is this `data:` payload a §4 `Event`?
 *
 * The envelope's own fields, not a JSON-Schema validator: `v`/`seq`/`cursor`/`run_id`/
 * `thread_id`/`type`/`payload` are everything the reducer indexes on, so anything else
 * is a protocol break rather than a variant to render. `payload` stays untyped —
 * narrowing it per event type is the reducer's job (`lib/reduce.ts`).
 */
export function asEvent(
  raw: string,
): { ok: true; event: Event } | { ok: false; reason: ProtocolIssue["reason"] } {
  let value: unknown;
  try {
    value = JSON.parse(raw);
  } catch {
    return { ok: false, reason: "not_json" };
  }
  if (typeof value !== "object" || value === null) {
    return { ok: false, reason: "not_an_event" };
  }
  const candidate = value as Partial<Event>;
  if (
    typeof candidate.seq !== "number" ||
    typeof candidate.cursor !== "number" ||
    typeof candidate.run_id !== "string" ||
    typeof candidate.thread_id !== "string" ||
    typeof candidate.type !== "string" ||
    typeof candidate.payload !== "object" ||
    candidate.payload === null
  ) {
    return { ok: false, reason: "not_an_event" };
  }
  if (candidate.v !== 1) return { ok: false, reason: "unknown_version" };
  return { ok: true, event: value as Event };
}

const defaultSleep = (ms: number, signal: AbortSignal): Promise<void> =>
  new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new DOMException("aborted", "AbortError"));
      return;
    }
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = (): void => {
      clearTimeout(timer);
      reject(new DOMException("aborted", "AbortError"));
    };
    signal.addEventListener("abort", onAbort, { once: true });
  });

/** What one connection attempt decided. */
type Outcome =
  /** The stream ended or broke without an answer: reconnect from the cursor. */
  | { kind: "retry" }
  /** A client-side 4xx. Asking again gets the same answer. */
  | { kind: "fatal"; cause: unknown }
  /** The watched run terminated, the server closed cleanly, or we were closed. */
  | { kind: "finished" };

/**
 * Open the stream and drive it until it is finished, closed, or out of retries.
 *
 * In words: connect → dispatch frames through the decoder → an orderly end is
 * *finished* if that run reached a terminal state and *retry* otherwise (a truncated
 * body is the normal network case, not an error) → reconnect from `cursor()`, which
 * §7's exclusive `after` makes "the last id we parsed".
 *
 * Every request sends `?after=` and never `Last-Event-ID`, so §7's precedence rule is
 * moot rather than relied upon: exactly one position is ever in flight.
 */
export function openEventStream(
  options: EventStreamOptions,
): EventStreamHandle {
  const doFetch = options.fetchImpl ?? ((input, init) => fetch(input, init));
  const sleep = options.sleep ?? defaultSleep;
  const stallMs = options.stallMs ?? DEFAULT_STALL_MS;
  const maxReconnects = options.maxReconnects ?? MAX_RECONNECTS;
  const armStall =
    options.armStall ??
    ((fire: () => void, ms: number) => {
      const timer = setTimeout(fire, ms);
      return () => clearTimeout(timer);
    });

  let cursor = options.after ?? 0;
  let terminal = false;
  /** The bound run reached `run.failed`/`run.cancelled`; its `error` frame may follow. */
  let awaitingError = false;
  let serverRetryMs: number | null = null;
  let attempt = 0;
  let closed = options.signal?.aborted ?? false;
  let conn: AbortController | null = null;
  let waking: AbortController | null = null;

  const abortReason = new DOMException("stream closed", "AbortError");
  if (options.signal && !options.signal.aborted) {
    options.signal.addEventListener(
      "abort",
      () => {
        closed = true;
        conn?.abort(abortReason);
        waking?.abort(abortReason);
      },
      { once: true },
    );
  }

  const report = (status: StreamStatus, cause?: unknown): void => {
    options.onStatus?.(status, cause);
  };

  const requestUrl = (): string => {
    const params = new URLSearchParams();
    params.set("after", String(cursor));
    if (options.runId !== undefined) params.set("run_id", options.runId);
    return `${streamPath(options.threadId)}?${params.toString()}`;
  };

  /** One frame out of the decoder. False means "stop reading this connection". */
  const applyMessage = (message: SseMessage): boolean => {
    if (message.comment) return true;
    const parsed = asEvent(message.data);
    if (!parsed.ok) {
      options.onProtocolIssue?.({
        reason: parsed.reason,
        raw: message.data,
        id: message.id,
      });
      // The row exists and will replay identically forever, so the cursor advances
      // anyway: leaving it behind would re-fetch the same undigestible frame on every
      // reconnect and never let the stream get past it.
      if (message.id !== null) {
        const id = Number(message.id);
        if (Number.isSafeInteger(id)) cursor = Math.max(cursor, id);
      }
      return true;
    }
    const event = parsed.event;
    cursor = Math.max(cursor, event.cursor);
    // Only frames the *bound run* wrote itself decide this stream's lifecycle — the
    // client mirror of `app/agent/sse.py`'s `owns_stream` (T10.3). A parent-bound stream
    // also carries a delegated child's frames (they join by `source_run_id`), and a
    // child that finishes first is not a reason to stop listening: stopping here would
    // cut the parent's own tail — its `tool_call.completed`, its final answer, its own
    // `run.finished` — off the wire, which the panel renders as a task card stuck on
    // "running" and a composer that never stops offering `stop`. A bound run's
    // failed/cancelled terminal is *also* not its last frame: §7 sends an `error` frame
    // after it carrying the reason, so the reader waits for that before hanging up.
    const owned = options.runId === undefined || event.run_id === options.runId;
    if (owned) {
      if (STREAM_END_EVENTS.has(event.type)) {
        terminal = true;
      } else if (isTerminalEvent(event.type)) {
        awaitingError = true;
      } else if (event.type === "error" && awaitingError) {
        terminal = true;
      }
    }
    // Progress of any kind refills the budget: a stream that ran for an hour and then
    // dropped deserves the same ten attempts a fresh one does.
    attempt = 0;
    try {
      options.onEvent(event);
    } catch (cause) {
      // A throwing consumer is the panel's bug, not the transport's — but tearing down
      // the stream over it would hide the bug *and* lose the rest of the transcript.
      report("failed", cause);
    }
    return !(terminal && options.runId !== undefined);
  };

  const readOnce = async (): Promise<Outcome> => {
    const controller = new AbortController();
    conn = controller;
    if (closed) controller.abort(abortReason);
    // A one-slot array rather than a local variable: TypeScript's control-flow analysis
    // cannot see the assignment made inside `rearmStall`, so a local would stay narrowed
    // to `null` at every read site ("this expression is not callable, type never").
    const armed: Array<() => void> = [];
    const rearmStall = (): void => {
      while (armed.length > 0) armed.pop()?.();
      // Bytes are the only liveness proof this protocol offers (§7's ping is a comment
      // frame with no id), so silence for three heartbeats ends this connection.
      armed.push(
        armStall(() => controller.abort(new Error("stream stalled")), stallMs),
      );
    };
    const stopStall = (): void => {
      while (armed.length > 0) armed.pop()?.();
    };
    try {
      const response = await doFetch(requestUrl(), {
        method: "GET",
        headers: { Accept: "text/event-stream" },
        credentials: "same-origin",
        signal: controller.signal,
      });
      if (!response.ok) {
        // 400/401/403/404 are answers about *this* request; 429 and 5xx are the
        // server's problem and worth backing off for.
        const clientSide =
          response.status >= 400 &&
          response.status < 500 &&
          response.status !== 429;
        return clientSide
          ? {
              kind: "fatal",
              cause: new Error(`stream answered ${response.status}`),
            }
          : { kind: "retry" };
      }
      if (response.body === null) return { kind: "retry" };

      const reader = response.body.getReader();
      const decode = new TextDecoder();
      const frames = new SseDecoder();
      rearmStall();
      for (;;) {
        const { value, done } = await reader.read();
        if (done) {
          // A frame the server never terminated is still a frame (§7 always ends one,
          // so this only fires on a truncated body) and dispatching it is the
          // difference between "the answer is complete" and a bubble stuck open.
          for (const message of frames.end()) applyMessage(message);
          if (frames.retryMs !== null) serverRetryMs = frames.retryMs;
          // A clean close with the bound run already failed/cancelled counts as
          // finished even if its `error` frame never came — the terminal itself was
          // dispatched, and a reconnect would only replay an absent frame forever.
          return { kind: terminal || awaitingError ? "finished" : "retry" };
        }
        // Bytes arrived, so the connection is alive: the watchdog is off while the
        // frames are dispatched and re-armed after. A consumer that takes a long time
        // cannot trip a timer for a socket it already read from.
        stopStall();
        let stop = false;
        for (const message of frames.push(
          decode.decode(value, { stream: true }),
        )) {
          if (!applyMessage(message)) stop = true;
        }
        // Read after dispatching: `retry:` arrives as a frame of its own, so the decoder
        // is the only place that has seen it by the time a reconnect is due.
        if (frames.retryMs !== null) serverRetryMs = frames.retryMs;
        if (stop) return { kind: "finished" };
        rearmStall();
      }
    } catch {
      // Three shapes reach here: the stall watchdog fired, the body threw mid-read, or
      // `close()`/the caller's signal aborted us. `closed` is set before every abort we
      // cause, so it is the discriminator — a stall is a dropped connection worth
      // re-establishing, a close is the end of the reader's life.
      return { kind: closed ? "finished" : "retry" };
    } finally {
      stopStall();
      if (conn === controller) conn = null;
    }
  };

  const drive = async (): Promise<void> => {
    for (;;) {
      if (closed) {
        report("closed");
        return;
      }
      // Reported per attempt, not once: "the stream is carrying facts again" is the fact
      // a reconnect banner needs to disappear, and `open` before the first byte of a
      // second attempt would be a lie the UI has to unwind.
      report("open");
      const outcome = await readOnce();
      if (closed) {
        report("closed");
        return;
      }
      if (outcome.kind === "fatal") {
        report("failed", outcome.cause);
        return;
      }
      if (outcome.kind === "finished") {
        report("closed");
        return;
      }
      if (attempt >= maxReconnects) {
        report("failed", new Error(`gave up after ${attempt} reconnects`));
        return;
      }
      attempt += 1;
      const base = serverRetryMs ?? DEFAULT_RETRY_MS;
      const delayMs = Math.min(MAX_RETRY_MS, base * 2 ** (attempt - 1));
      report("reconnecting", { attempt, delayMs, cursor });
      const wake = new AbortController();
      waking = wake;
      if (closed) wake.abort(abortReason);
      try {
        await sleep(delayMs, wake.signal);
      } catch {
        waking = null;
        continue;
      }
      waking = null;
    }
  };

  const done = drive();
  return {
    done,
    close() {
      closed = true;
      conn?.abort(abortReason);
      waking?.abort(abortReason);
    },
    cursor: () => cursor,
    sawTerminal: () => terminal,
  };
}
