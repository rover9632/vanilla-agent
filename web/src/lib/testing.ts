/**
 * Test-only builders for the wire shapes (`Event`, SSE frames).
 *
 * Not imported by any page: this file exists so a fixture is spelled once and a test
 * states only what it is testing. The defaults mirror what the producers emit —
 * `app/agent/events.py` for the envelope, `app/agent/sse.py`'s `encode_event` for a
 * frame — so a test that passes here is passing against a realistic line.
 */

import type { Event, EventType } from "@/types/generated/api";

let seqClock = 0;
let cursorClock = 0;

/** Reset the id clocks so one test cannot inherit another's numbering. */
export function resetClocks(): void {
  seqClock = 0;
  cursorClock = 0;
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
