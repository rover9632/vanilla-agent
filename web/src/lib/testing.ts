/**
 * Test-only builders for the wire shapes (`Event`, SSE frames) and the transcript's inputs
 * (`MessageView`, the reducer's `RunUi`/`BubbleUi`).
 *
 * Not imported by any page: this file exists so a fixture is spelled once and a test
 * states only what it is testing. The defaults mirror what the producers emit —
 * `app/agent/events.py` for the envelope, `app/agent/sse.py`'s `encode_event` for a
 * frame, `app/agent/loop.py`'s `_persist_*` for a message row — so a test that passes here
 * is passing against a realistic line.
 */

import type { BubbleUi, RunUi, ToolCallUi } from "@/lib/reduce";
import type {
  Event,
  EventType,
  Interrupt,
  InterruptPage,
  MessagePartView,
  MessageView,
  ResolveResponse,
} from "@/types/generated/api";

let seqClock = 0;
let cursorClock = 0;
let messageClock = 0;
let interruptClock = 0;

/** Reset the id clocks so one test cannot inherit another's numbering. */
export function resetClocks(): void {
  seqClock = 0;
  cursorClock = 0;
  messageClock = 0;
  interruptClock = 0;
}

export interface EventInit {
  runId?: string;
  threadId?: string;
  type?: EventType;
  payload?: Record<string, unknown>;
  /** Override instead of letting the clock run — used to build replays. */
  seq?: number;
  cursor?: number;
  sourceRunId?: string | null;
}

export function makeEvent(init: EventInit): Event {
  return {
    v: 1,
    seq: init.seq ?? (seqClock += 1),
    cursor: init.cursor ?? (cursorClock += 1),
    ts: new Date(0).toISOString(),
    thread_id: init.threadId ?? "thread-1",
    run_id: init.runId ?? "run-1",
    source_run_id: init.sourceRunId ?? null,
    type: init.type ?? "text.delta",
    payload: init.payload ?? { text: "" },
  };
}

/**
 * The `id:`/`event:`/`data:` frame `encode_event` writes for one event, including the
 * blank line that dispatches it. Splitting `data` per line is what the spec requires
 * and what the server does, so a payload containing a newline is a legal frame.
 */
export function encodeFrame(event: Event): string {
  const data = JSON.stringify(event);
  const lines = data.split("\n").map((line) => `data: ${line}`);
  return `id: ${event.cursor}\nevent: ${event.type}\n${lines.join("\n")}\n\n`;
}

/** `: ping\n\n` — §7's keep-alive comment frame, which is never an event. */
export function pingFrame(): string {
  return ": ping\n\n";
}

/** `retry: <ms>\n\n` — the reconnect advice `sse.py` sends once at stream start. */
export function retryFrame(ms: number): string {
  return `retry: ${ms}\n\n`;
}

/** A `Response`-shaped body fed to a fake fetch: the frames are pushed as chunks, in
 *  the order given, so a test can put a chunk boundary exactly where a real socket
 *  would put one. */
export function streamResponse(chunks: string[], status = 200): Response {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      const encoder = new TextEncoder();
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new Response(body, {
    status,
    headers: { "content-type": "text/event-stream" },
  });
}

/** A JSON `Response`, the shape every §7 route answers with. */
export function fakeJsonResponse(
  body: unknown,
  status = 200,
  headers: Record<string, string> = {},
): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", ...headers },
  });
}

/** A non-JSON `Response`: what a proxy error page or a Starlette plain-text answer looks
 *  like from here, and the reason the client has a `malformed_response` code at all. */
export function fakeHtmlResponse(body: string, status = 200): Response {
  return new Response(body, {
    status,
    headers: { "content-type": "text/html; charset=utf-8" },
  });
}

/** A `fetch` stand-in that answers from a list, recording the URLs it was asked for. */
export function fakeFetch(
  responses: Array<Response | (() => Response) | ((url: string) => Response)>,
): {
  fetchImpl: (input: string, init?: RequestInit) => Promise<Response>;
  urls: string[];
  inits: RequestInit[];
} {
  const urls: string[] = [];
  const inits: RequestInit[] = [];
  let calls = 0;
  const fetchImpl = async (
    input: string,
    init?: RequestInit,
  ): Promise<Response> => {
    urls.push(input);
    inits.push(init ?? {});
    const entry = responses[Math.min(calls, responses.length - 1)];
    calls += 1;
    const response =
      typeof entry === "function"
        ? (entry as (url: string) => Response)(input)
        : entry;
    return response;
  };
  return { fetchImpl, urls, inits };
}

/** A sleep that records the delay and resolves immediately — the reconnect path is then
 *  asserted on numbers, not on wall-clock time. */
export function fakeSleep(): {
  sleep: (ms: number, signal: AbortSignal) => Promise<void>;
  delays: number[];
} {
  const delays: number[] = [];
  const sleep = async (ms: number, signal: AbortSignal): Promise<void> => {
    delays.push(ms);
    if (signal.aborted) throw new Error("aborted");
  };
  return { sleep, delays };
}

// —— transcript inputs ————————————————————————————————————————————————————————

/** One `message_part`. Payload keys are the ones `app/agent/loop.py` writes: `{text}` for
 *  text/thinking, `{id, name, arguments}` for a call, `{call_id, name, content, ok}` for a
 *  result — a fixture that renames them tests a shape the service never emits. */
export function makePart(
  type: MessagePartView["type"],
  payload: Record<string, unknown> = {},
): MessagePartView {
  return { type, payload, artifact_id: null };
}

export interface MessageInit {
  role: MessageView["role"];
  parts: MessagePartView[];
  /** `null` is a real case: the row a losing idempotent race left behind. */
  runId?: string | null;
  id?: string;
  seq?: number;
  clientMsgId?: string | null;
  /** Override for the timestamp fallback tests: a row's wall-clock line was added
   *  after the columns, so the `created_at` half of the rule needs its own knob. */
  createdAt?: string;
}

export function makeMessage(init: MessageInit): MessageView {
  messageClock += 1;
  return {
    id: init.id ?? `msg-${messageClock}`,
    seq: init.seq ?? messageClock,
    role: init.role,
    run_id: init.runId ?? null,
    client_msg_id: init.clientMsgId ?? null,
    created_at: init.createdAt ?? new Date(0).toISOString(),
    parts: init.parts,
  };
}

/** A row whose whole content is one text part, which is every user row there is. */
export function makeTextMessage(
  role: MessageView["role"],
  text: string,
  init: {
    runId?: string | null;
    id?: string;
    createdAt?: string;
  } = {},
): MessageView {
  return makeMessage({
    role,
    parts: [makePart("text", { text })],
    runId: init.runId,
    id: init.id,
    createdAt: init.createdAt,
  });
}

/** A tool call as the fold holds it: args are text, the result is a bounded preview. */
export function makeToolCallUi(init: Partial<ToolCallUi> = {}): ToolCallUi {
  return {
    index: 0,
    callId: "call_a",
    name: "read_file",
    args: '{"path": "notes/a.txt"}',
    status: "completed",
    resultChars: null,
    code: null,
    preview: null,
    artifactId: null,
    ...init,
  };
}

export function makeBubbleUi(init: Partial<BubbleUi> = {}): BubbleUi {
  return {
    key: "run-1:1",
    runId: "run-1",
    seq: 1,
    turn: 1,
    model: "gpt-x",
    text: "",
    thinking: "",
    toolCalls: [],
    status: "completed",
    messageId: null,
    stopReason: null,
    abortedReason: null,
    implicit: false,
    ...init,
  };
}

/** A run with `bubbles` and nothing else interesting; override any field per test. */
export function makeRunUi(init: Partial<RunUi> = {}): RunUi {
  return {
    runId: "run-1",
    status: "completed",
    model: "gpt-x",
    lastSeq: 1,
    lastCursor: 1,
    gap: false,
    sawRunStarted: true,
    bubbles: [makeBubbleUi()],
    usage: null,
    terminal: null,
    error: null,
    notes: [],
    steers: {},
    interrupts: {},
    // T10.3: the default factory run is one the user started, not a delegated one, so the
    // transcript filter (`runs`) and the fold (`foldedRuns`) agree for every existing test.
    parentRunId: null,
    delegations: {},
    ignored: {},
    ...init,
  };
}

// — HITL rows ————————————————————————————————————————————————————————————————————

export interface InterruptInit {
  id?: string;
  runId?: string;
  type?: Interrupt["type"];
  /** The row's own `prompt_json` shape (`hitl/prompts.py`), un-narrowed on purpose: the
   *  point of most of these fixtures is what a *bad* prompt does to the card. */
  prompt?: Record<string, unknown>;
  status?: Interrupt["status"];
  response?: Record<string, unknown> | null;
  toolCallId?: number | null;
  /** Minutes from the epoch, so a fixture's ordering is written down rather than implied
   *  by a clock the test does not control. */
  ageMin?: number;
  timeoutMin?: number;
}

/**
 * One `interrupt` row as `GET /interrupts` sends it.
 *
 * `created_at` / `timeout_at` are explicit minutes because every interesting assertion here
 * is about a *deadline*: "overdue drops the row", "the countdown says 4m 12s", "the oldest
 * wait is on top". A fixture built from `Date.now()` would make each of those a race.
 */
export function makeInterrupt(init: InterruptInit = {}): Interrupt {
  interruptClock += 1;
  const created = (init.ageMin ?? interruptClock) * 60_000;
  const timeout = init.timeoutMin ?? created / 60_000 + 30;
  return {
    id: init.id ?? `int-${interruptClock}`,
    run_id: init.runId ?? "run-1",
    tool_call_id: init.toolCallId ?? 42,
    type: init.type ?? "permission",
    prompt: init.prompt ?? {
      tool: "bash",
      kind: "exec",
      target: "git push origin main",
      mode: "default",
      reason: "a configuration rule requires approval (pattern 'bash *')",
      grant_pattern: "bash *",
      scopes: ["once", "session"],
    },
    status: init.status ?? "pending",
    response: init.response ?? null,
    created_at: new Date(created).toISOString(),
    timeout_at: new Date(timeout * 60_000).toISOString(),
    resolved_at: null,
    resolver_user_id: null,
  };
}

/** A `GET /interrupts` page: the rows plus the server's "there may be more" flag. */
export function makeInterruptPage(
  interrupts: Interrupt[],
  truncated = false,
): InterruptPage {
  return { interrupts, truncated };
}

/** A `POST /resolve` response, per `api/interrupts.py::ResolveResponse`. */
export function makeResolveResponse(
  init: Partial<ResolveResponse> & { interrupt?: Interrupt } = {},
): ResolveResponse {
  return {
    interrupt: init.interrupt ?? makeInterrupt({ status: "resolved" }),
    delivered: init.delivered ?? "waiter",
    resume_reason: init.resume_reason ?? null,
    resumed_calls: init.resumed_calls ?? 0,
  };
}
