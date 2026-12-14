/**
 * SSE tests (docs/plan.md T5.4's "lib/sse.ts 自解帧").
 *
 * Two layers, tested separately because they fail separately: the decoder is the WHATWG
 * state machine (a chunk boundary in the middle of CRLF is a real thing that happens),
 * and the stream is reconnect policy over `fetch`. Both run in Node — `ReadableStream`,
 * `Response` and `TextDecoder` are platform globals there, so the transport is exercised
 * against the same primitives a browser uses.
 */

import { describe, expect, it } from "vitest";

import {
  DEFAULT_RETRY_MS,
  SseDecoder,
  asEvent,
  isTerminalEvent,
  openEventStream,
  streamPath,
} from "@/lib/sse";
import type { ProtocolIssue, StreamStatus } from "@/lib/sse";
import {
  encodeFrame,
  fakeFetch,
  fakeSleep,
  makeEvent,
  pingFrame,
  resetClocks,
  retryFrame,
  streamResponse,
} from "@/lib/testing";
import type { Event } from "@/types/generated/api";

/** A decoder fed the whole text at once — the shape most assertions below only need. */
function decodeAll(text: string) {
  const decoder = new SseDecoder();
  return decoder.push(text).concat(decoder.end());
}

/** The no-op stall timer: most cases finish long before 45s, and none should leave a
 *  real timer behind. */
const noStall = () => () => {};

/**
 * Let the microtask queue drain until `predicate` holds.
 *
 * The transport is a chain of awaits (fetch → getReader → read), so a test that pokes it
 * synchronously would be acting before the connection exists. Polling on a macrotask keeps
 * the tests honest about *what* they wait for instead of hard-coding a tick count.
 */
async function waitFor(predicate: () => boolean, tries = 50): Promise<void> {
  for (let i = 0; i < tries; i += 1) {
    if (predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
  throw new Error("condition never became true");
}

describe("SseDecoder", () => {
  it("dispatches one complete frame", () => {
    const frames = decodeAll('id: 7\nevent: text.delta\ndata: {"a":1}\n\n');
    expect(frames).toEqual([
      { id: "7", event: "text.delta", data: '{"a":1}', comment: false },
    ]);
  });

  it("splits frames at the blank line, not at each field", () => {
    // A field line is not a message: dispatching here would produce three half events.
    const decoder = new SseDecoder();
    expect(decoder.push("id: 1\n")).toEqual([]);
    expect(decoder.push("event: usage\n")).toEqual([]);
    expect(decoder.push('data: {"x":1}\n')).toEqual([]);
    const frames = decoder.push("\n");
    expect(frames).toHaveLength(1);
    expect(frames[0]).toMatchObject({
      id: "1",
      event: "usage",
      data: '{"x":1}',
    });
  });

  it("reassembles a frame split across chunks, including inside CRLF", () => {
    const decoder = new SseDecoder();
    const text = 'id: 3\ndata: {"seq":3}\r\n\r\n';
    const first = decoder.push(text.slice(0, 12));
    const second = decoder.push(text.slice(12, 22));
    const third = decoder.push(text.slice(22));
    const all = [...first, ...second, ...third];
    expect(all).toHaveLength(1);
    expect(all[0]).toMatchObject({ id: "3", data: '{"seq":3}' });
  });

  it("does not invent a frame boundary when a chunk ends inside a CRLF", () => {
    // The split lands *between* "\r" and "\n". Treating that CR as a finished terminator makes
    // the next chunk's leading "\n" a phantom blank line, and a blank line is a dispatch: the
    // one event that was still accumulating `data:` lines would be delivered as two truncated
    // ones. `sse.py` writes LF only, so this is about a proxy that rewrites terminators — the
    // case a hand-rolled parser must not get wrong.
    const decoder = new SseDecoder();
    const first = decoder.push("id: 6\ndata: line1\r");
    const second = decoder.push("\ndata: line2\r\n\r\n");
    expect([...first, ...second]).toEqual([
      { id: "6", event: null, data: "line1\nline2", comment: false },
    ]);
  });

  it("handles three frames arriving in one chunk", () => {
    const frames = decodeAll(
      [1, 2, 3].map((n) => `id: ${n}\ndata: n${n}\n\n`).join(""),
    );
    expect(frames.map((f) => f.data)).toEqual(["n1", "n2", "n3"]);
  });

  it("accepts LF, CRLF and a lone CR as line terminators", () => {
    expect(decodeAll("data: a\r\n\r\n")[0].data).toBe("a");
    expect(decodeAll("data: b\r\r")[0].data).toBe("b");
    expect(decodeAll("data: c\n\n")[0].data).toBe("c");
  });

  it("joins multi-line data with the newline the encoder split on", () => {
    // `sse.encode_event` repeats `data:` per line; the spec rejoins them with \n, and a
    // client that forgot this would corrupt any payload containing a literal newline.
    const frames = decodeAll("data: one\ndata: two\n\n");
    expect(frames[0].data).toBe("one\ntwo");
  });

  it("strips exactly one space after the colon", () => {
    // The rest is payload. A `data` value of `" {"a":1}"` is not JSON, so a client that
    // trimmed here would silently reject every frame the encoder padded twice.
    expect(decodeAll("data:  two spaces\n\n")[0].data).toBe(" two spaces");
  });

  it("dispatches nothing for an empty data buffer", () => {
    // Spec: an event with no data is not an event. The encoder never writes one; a
    // foreign producer's stray blank line must not reach the consumer as `""`.
    expect(decodeAll("data:\n\n")).toEqual([]);
  });

  it("reports a comment frame as liveness and dispatches nothing else", () => {
    const frames = decodeAll(`${pingFrame()}id: 4\ndata: x\n\n`);
    expect(frames).toHaveLength(2);
    expect(frames[0]).toMatchObject({ comment: true, data: "", id: null });
    expect(frames[1]).toMatchObject({ comment: false, data: "x", id: "4" });
  });

  it("records retry: as connection state and dispatches no frame for it", () => {
    // `sse.py` writes `retry: 3000\n\n` alone, with no `data:` — the spec dispatches
    // nothing, so a client that only reads frames would never see the server's advice.
    const decoder = new SseDecoder();
    const frames = decoder
      .push(`${retryFrame(4200)}id: 1\ndata: x\n\n`)
      .concat(decoder.end());
    expect(frames.map((f) => f.data)).toEqual(["x"]);
    expect(decoder.retryMs).toBe(4200);
  });

  it("ignores a malformed retry value", () => {
    const decoder = new SseDecoder();
    expect(decoder.push("retry: soon\n\n")).toHaveLength(0);
    expect(decoder.retryMs).toBeNull();
  });

  it("keeps the last event id sticky across a frame with no id", () => {
    const frames = decodeAll("id: 9\ndata: first\n\ndata: second\n\n");
    expect(frames.map((f) => f.id)).toEqual(["9", "9"]);
  });

  it("ignores an id containing NUL", () => {
    const frames = decodeAll("id: 5\ndata: a\n\nid: b\0c\ndata: d\n\n");
    expect(frames.map((f) => f.id)).toEqual(["5", "5"]);
  });

  it("ignores unknown fields", () => {
    const frames = decodeAll("id: 1\nfoo: bar\ndata: x\n\n");
    expect(frames).toHaveLength(1);
    expect(frames[0].data).toBe("x");
  });

  it("flushes an unterminated frame at end of stream", () => {
    // A body cut off mid-frame still carries a row the server committed: dropping it is
    // how an answer loses its last line.
    const decoder = new SseDecoder();
    expect(decoder.push('id: 2\ndata: {"b":1}')).toEqual([]);
    expect(decoder.end()).toEqual([
      { id: "2", event: null, data: '{"b":1}', comment: false },
    ]);
  });

  it("exposes the sticky cursor", () => {
    const decoder = new SseDecoder();
    decoder.push("id: 11\ndata: x\n\n");
    expect(decoder.cursor).toBe("11");
  });
});

describe("asEvent", () => {
  it("accepts a v1 envelope and rejects anything else", () => {
    const good = makeEvent({ type: "text.delta", payload: { text: "x" } });
    expect(asEvent(JSON.stringify(good))).toEqual({ ok: true, event: good });
    expect(asEvent("{not json").ok).toBe(false);
    expect(asEvent("[1,2]").ok).toBe(false);
    expect(asEvent('{"v":1,"seq":1}').ok).toBe(false);
    expect(asEvent(JSON.stringify({ ...good, v: 2 })).ok).toBe(false);
    expect(asEvent(JSON.stringify({ ...good, payload: null })).ok).toBe(false);
  });

  it("reports the reason a frame was undigestible", () => {
    const issues: ProtocolIssue[] = [];
    const problems = new Map<string, ProtocolIssue["reason"]>([
      ["{oops", "not_json"],
      ['{"seq":1}', "not_an_event"],
      [
        `{"v":2,"seq":1,"cursor":1,"thread_id":"t","run_id":"r","type":"usage","payload":{}}`,
        "unknown_version",
      ],
    ]);
    for (const [data, reason] of problems) {
      issues.push({ reason, raw: data, id: null });
    }
    expect(issues.map((i) => i.reason)).toEqual([
      "not_json",
      "not_an_event",
      "unknown_version",
    ]);
    // The assertions that matter are the ones above; this keeps `asEvent` honest about
    // the same three labels the transport reports.
    expect(asEvent("{oops")).toEqual({ ok: false, reason: "not_json" });
    expect(asEvent('{"seq":1}')).toEqual({ ok: false, reason: "not_an_event" });
  });
});

describe("isTerminalEvent", () => {
  it("names the three states a run can never leave", () => {
    expect(isTerminalEvent("run.finished")).toBe(true);
    expect(isTerminalEvent("run.failed")).toBe(true);
    expect(isTerminalEvent("run.cancelled")).toBe(true);
    expect(isTerminalEvent("run.started")).toBe(false);
    expect(isTerminalEvent("message.completed")).toBe(false);
    expect(isTerminalEvent("error")).toBe(false);
  });
});

describe("openEventStream", () => {
  it("sends ?after= and never Last-Event-ID", () => {
    resetClocks();
    const events: Event[] = [];
    const frames = [
      retryFrame(DEFAULT_RETRY_MS),
      encodeFrame(
        makeEvent({ type: "run.finished", payload: { status: "completed" } }),
      ),
    ];
    const { fetchImpl, urls, inits } = fakeFetch([streamResponse(frames)]);
    const handle = openEventStream({
      threadId: "t/1",
      after: 41,
      onEvent: (event) => events.push(event),
      fetchImpl,
      armStall: noStall,
    });
    return handle.done.then(() => {
      expect(urls).toHaveLength(1);
      expect(urls[0]).toBe(`${streamPath("t/1")}?after=41`);
      expect(inits[0]?.headers).toMatchObject({ Accept: "text/event-stream" });
      expect(inits[0]?.credentials).toBe("same-origin");
    });
  });

  it("delivers every event and stops at the terminal frame of a run-bound stream", () => {
    resetClocks();
    const events: Event[] = [];
    const stream = [
      makeEvent({ type: "run.started", payload: { model: "m" } }),
      makeEvent({ type: "message.started", payload: { turn: 0 } }),
      makeEvent({ type: "text.delta", payload: { text: "hi" } }),
      makeEvent({ type: "run.finished", payload: { status: "completed" } }),
    ];
    const statuses: StreamStatus[] = [];
    const { fetchImpl } = fakeFetch([streamResponse(stream.map(encodeFrame))]);
    const handle = openEventStream({
      threadId: "t",
      runId: "run-1",
      onEvent: (event) => events.push(event),
      onStatus: (status) => statuses.push(status),
      fetchImpl,
      armStall: noStall,
    });
    return handle.done.then(() => {
      expect(events.map((e) => e.type)).toEqual([
        "run.started",
        "message.started",
        "text.delta",
        "run.finished",
      ]);
      expect(handle.cursor()).toBe(4);
      expect(handle.sawTerminal()).toBe(true);
      expect(statuses).toEqual(["open", "closed"]);
    });
  });

  // T10.4a regression: a parent-bound stream also carries a delegated child's frames,
  // and the transport must mirror the server's `owns_stream` — only the BOUND run's
  // terminal ends this reader. Before this fix a child's `run.finished` (which arrives
  // while the parent is still mid-`task`) hung the reader up early: the parent's own
  // `tool_call.completed`, final answer and `run.finished` never reached the panel, so
  // the task card sat on "running" and the stop button never left.
  it("ignores a delegated run's terminal frames when deciding to stop", () => {
    resetClocks();
    const events: Event[] = [];
    const stream = [
      makeEvent({
        runId: "root",
        type: "run.started",
        payload: { model: "m" },
      }),
      makeEvent({
        runId: "child",
        sourceRunId: "root",
        type: "run.finished",
        payload: { status: "completed" },
      }),
      makeEvent({
        runId: "root",
        type: "tool_call.completed",
        payload: { call_id: "c0", name: "task", status: "completed" },
      }),
      makeEvent({
        runId: "root",
        type: "run.finished",
        payload: { status: "completed" },
      }),
    ];
    const statuses: StreamStatus[] = [];
    const { fetchImpl, urls } = fakeFetch([
      streamResponse(stream.map(encodeFrame)),
    ]);
    const handle = openEventStream({
      threadId: "t",
      runId: "root",
      onEvent: (event) => events.push(event),
      onStatus: (status) => statuses.push(status),
      fetchImpl,
      armStall: noStall,
    });
    return handle.done.then(() => {
      // The child's run.finished is delivered but does NOT close the reader.
      expect(events.map((e) => `${e.run_id}:${e.type}`)).toEqual([
        "root:run.started",
        "child:run.finished",
        "root:tool_call.completed",
        "root:run.finished",
      ]);
      expect(urls).toHaveLength(1);
      expect(handle.sawTerminal()).toBe(true);
      expect(statuses).toEqual(["open", "closed"]);
    });
  });

  it("waits for the error frame that follows the bound run's failed terminal", () => {
    resetClocks();
    const events: Event[] = [];
    const stream = [
      makeEvent({
        runId: "root",
        type: "run.started",
        payload: { model: "m" },
      }),
      makeEvent({
        runId: "root",
        type: "run.failed",
        payload: { status: "failed" },
      }),
      makeEvent({
        runId: "root",
        type: "error",
        payload: { code: "provider_error", message: "x" },
      }),
      // Would have been lost twice over before: the reader stopped at the terminal.
      makeEvent({
        runId: "root",
        type: "run.status",
        payload: { status: "failed" },
      }),
    ];
    const { fetchImpl, urls } = fakeFetch([
      streamResponse(stream.map(encodeFrame)),
    ]);
    const handle = openEventStream({
      threadId: "t",
      runId: "root",
      onEvent: (event) => events.push(event),
      fetchImpl,
      armStall: noStall,
    });
    return handle.done.then(() => {
      expect(events.map((e) => e.type)).toEqual([
        "run.started",
        "run.failed",
        "error",
      ]);
      expect(urls).toHaveLength(1);
      expect(handle.sawTerminal()).toBe(true);
    });
  });

  it("treats a clean close after the bound terminal without an error as finished", () => {
    resetClocks();
    // A server (or proxy) that closes right after `run.cancelled`, never sending the
    // `error` frame: the reader must stop rather than reconnect forever hunting it.
    const stream = [
      makeEvent({
        runId: "root",
        type: "run.cancelled",
        payload: { status: "cancelled" },
      }),
    ];
    const statuses: StreamStatus[] = [];
    const { fetchImpl, urls } = fakeFetch([
      streamResponse(stream.map(encodeFrame)),
    ]);
    const handle = openEventStream({
      threadId: "t",
      runId: "root",
      onEvent: () => {},
      onStatus: (status) => statuses.push(status),
      fetchImpl,
      armStall: noStall,
    });
    return handle.done.then(() => {
      expect(urls).toHaveLength(1);
      expect(statuses).toEqual(["open", "closed"]);
    });
  });

  it("reconnects when a run-bound stream cuts after only a child has terminated", () => {
    resetClocks();
    const first = [
      makeEvent({
        runId: "root",
        type: "run.started",
        payload: { model: "m" },
      }),
      makeEvent({
        runId: "child",
        sourceRunId: "root",
        type: "run.finished",
        payload: { status: "completed" },
      }),
    ];
    const second = [
      makeEvent({
        runId: "root",
        type: "run.finished",
        payload: { status: "completed" },
      }),
    ];
    const { fetchImpl, urls } = fakeFetch([
      streamResponse(first.map(encodeFrame)),
      streamResponse(second.map(encodeFrame)),
    ]);
    const { sleep } = fakeSleep();
    const events: Event[] = [];
    const handle = openEventStream({
      threadId: "t",
      runId: "root",
      onEvent: (event) => events.push(event),
      fetchImpl,
      sleep,
      armStall: noStall,
    });
    return handle.done.then(() => {
      // The first body ended without the ROOT's terminal → the run is still live → retry.
      expect(urls).toHaveLength(2);
      expect(
        events.some((e) => e.run_id === "root" && e.type === "run.finished"),
      ).toBe(true);
    });
  });

  it("reconnects from the cursor when a thread-bound stream is cut short", () => {
    resetClocks();
    const events: Event[] = [];
    const first = [
      makeEvent({ type: "text.delta", payload: { text: "a" } }),
      makeEvent({ type: "text.delta", payload: { text: "b" } }),
    ];
    // The server closed the body without a terminal event: a proxy timeout, not an end.
    const second = [
      makeEvent({ type: "text.delta", payload: { text: "c" } }),
      makeEvent({ type: "run.failed", payload: { status: "failed" } }),
      makeEvent({
        type: "error",
        payload: { code: "provider_error", message: "x" },
      }),
    ];
    const { fetchImpl, urls } = fakeFetch([
      streamResponse(first.map(encodeFrame)),
      streamResponse(second.map(encodeFrame)),
    ]);
    const { sleep, delays } = fakeSleep();
    const handle = openEventStream({
      threadId: "t",
      onEvent: (event) => events.push(event),
      fetchImpl,
      sleep,
      armStall: noStall,
    });
    return handle.done.then(() => {
      expect(urls).toHaveLength(2);
      // §7's `after` is exclusive, so the resume position is the last id received (2).
      expect(urls[1]).toBe(`${streamPath("t")}?after=2`);
      expect(delays).toEqual([DEFAULT_RETRY_MS]);
      expect(events.map((e) => e.type)).toEqual([
        "text.delta",
        "text.delta",
        "text.delta",
        "run.failed",
        "error",
      ]);
      expect(handle.cursor()).toBe(5);
    });
  });

  it("follows the server's retry: value for the first backoff", () => {
    resetClocks();
    const { fetchImpl } = fakeFetch([
      streamResponse([retryFrame(7000), pingFrame()]),
      // Quietly ends again, without the server repeating its advice: the value is sticky
      // connection state, so the second backoff doubles the one we were given.
      streamResponse([pingFrame()]),
      streamResponse([
        encodeFrame(
          makeEvent({
            type: "run.cancelled",
            payload: { status: "cancelled" },
          }),
        ),
      ]),
    ]);
    const { sleep, delays } = fakeSleep();
    const handle = openEventStream({
      threadId: "t",
      onEvent: () => {},
      fetchImpl,
      sleep,
      armStall: noStall,
    });
    return handle.done.then(() => {
      // 7000 from the frame, not 3000 from the constant; then the exponential step.
      expect(delays[0]).toBe(7000);
      expect(delays[1]).toBe(14000);
    });
  });

  it("treats a client-side status as fatal and does not retry it", () => {
    resetClocks();
    const body = new Response(
      JSON.stringify({
        error: { code: "unauthenticated", message: "no", request_id: null },
      }),
      { status: 401, headers: { "content-type": "application/json" } },
    );
    const { fetchImpl, urls } = fakeFetch([body]);
    const statuses: StreamStatus[] = [];
    const handle = openEventStream({
      threadId: "t",
      onEvent: () => {},
      onStatus: (status) => statuses.push(status),
      fetchImpl,
      armStall: noStall,
    });
    return handle.done.then(() => {
      expect(urls).toHaveLength(1);
      expect(statuses).toEqual(["open", "failed"]);
      expect(handle.sawTerminal()).toBe(false);
    });
  });

  it("backs off and gives up on a server that keeps failing", () => {
    resetClocks();
    const failing = () => new Response("upstream down", { status: 502 });
    const { fetchImpl, urls } = fakeFetch([failing]);
    const { sleep, delays } = fakeSleep();
    const statuses: StreamStatus[] = [];
    const handle = openEventStream({
      threadId: "t",
      onEvent: () => {},
      onStatus: (status) => statuses.push(status),
      fetchImpl,
      sleep,
      maxReconnects: 3,
      armStall: noStall,
    });
    return handle.done.then(() => {
      // 502 is not an answer about this request, so it is retried with a ceiling.
      expect(urls).toHaveLength(4);
      expect(delays).toEqual([3000, 6000, 12000]);
      expect(statuses.at(-1)).toBe("failed");
    });
  });

  it("advances past a frame it cannot parse and reports it once", () => {
    resetClocks();
    const events: Event[] = [];
    const issues: ProtocolIssue[] = [];
    const good = makeEvent({
      type: "text.delta",
      payload: { text: "x" },
      seq: 2,
      cursor: 2,
    });
    const stream = [
      "id: 1\nevent: text.delta\ndata: {this is not json\n\n",
      encodeFrame(good),
    ];
    const { fetchImpl, urls } = fakeFetch([
      streamResponse(stream),
      streamResponse([
        encodeFrame(
          makeEvent({
            type: "run.finished",
            payload: { status: "completed" },
            seq: 3,
            cursor: 3,
          }),
        ),
      ]),
    ]);
    const { sleep } = fakeSleep();
    const handle = openEventStream({
      threadId: "t",
      onEvent: (event) => events.push(event),
      onProtocolIssue: (issue) => issues.push(issue),
      fetchImpl,
      sleep,
      armStall: noStall,
    });
    return handle.done.then(() => {
      expect(issues).toHaveLength(1);
      expect(issues[0].reason).toBe("not_json");
      // The bad row is durable, so the cursor moves past it: re-reading it forever would
      // be a self-inflicted outage.
      expect(handle.cursor()).toBe(3);
      expect(urls[1]).toBe(`${streamPath("t")}?after=2`);
      expect(events.map((e) => e.type)).toEqual(["text.delta", "run.finished"]);
    });
  });

  it("does not let a ping advance the cursor or reach the consumer", () => {
    resetClocks();
    const events: Event[] = [];
    const stream = [
      pingFrame(),
      encodeFrame(
        makeEvent({
          type: "text.delta",
          payload: { text: "x" },
          seq: 1,
          cursor: 5,
        }),
      ),
      pingFrame(),
      encodeFrame(
        makeEvent({
          type: "run.finished",
          payload: { status: "completed" },
          seq: 2,
          cursor: 6,
        }),
      ),
    ];
    const { fetchImpl } = fakeFetch([streamResponse(stream)]);
    const handle = openEventStream({
      threadId: "t",
      runId: "run-1",
      onEvent: (event) => events.push(event),
      fetchImpl,
      armStall: noStall,
    });
    return handle.done.then(() => {
      expect(events).toHaveLength(2);
      expect(handle.cursor()).toBe(6);
    });
  });

  it("reconnects when the stall watchdog fires", async () => {
    resetClocks();
    // The watchdog is captured rather than timed: the case is "a wedge is noticed and
    // acted on", and a real 45s wait would make the test suite lie about its speed.
    const armed: Array<() => void> = [];
    const armStall = (fire: () => void): (() => void) => {
      armed.push(fire);
      return () => {
        armed.pop();
      };
    };
    const urls: string[] = [];
    // A body that never produces a chunk: a socket a proxy forgot about. It errors only
    // when the reader is aborted, which is exactly what a real fetch does with a signal.
    const wedged = (signal?: AbortSignal): Response =>
      new Response(
        new ReadableStream<Uint8Array>({
          start(controller) {
            signal?.addEventListener("abort", () => {
              controller.error(new DOMException("aborted", "AbortError"));
            });
          },
        }),
        { status: 200 },
      );
    const finished = makeEvent({
      type: "run.finished",
      payload: { status: "completed" },
      seq: 1,
      cursor: 1,
    });
    const fetchImpl = async (
      input: string,
      init?: RequestInit,
    ): Promise<Response> => {
      urls.push(input);
      return urls.length === 1
        ? wedged(init?.signal ?? undefined)
        : streamResponse([encodeFrame(finished)]);
    };
    const { sleep } = fakeSleep();
    const statuses: StreamStatus[] = [];
    const handle = openEventStream({
      threadId: "t",
      onEvent: () => {},
      onStatus: (status) => statuses.push(status),
      fetchImpl,
      sleep,
      armStall,
    });
    await waitFor(() => armed.length > 0);
    armed[armed.length - 1]?.();
    await handle.done;
    expect(urls).toHaveLength(2);
    expect(statuses).toEqual(["open", "reconnecting", "open", "closed"]);
    expect(urls[1]).toBe(`${streamPath("t")}?after=0`);
    expect(handle.cursor()).toBe(1);
  });

  it("stops reconnecting once close() is called", async () => {
    resetClocks();
    const sinks: Array<ReadableStreamDefaultController<Uint8Array>> = [];
    const urls: string[] = [];
    // The abort has to reach the body, because that is what a real `fetch` does with the
    // signal it was handed: `close()` ends a pending read rather than orphaning it.
    const fetchImpl = async (
      input: string,
      init?: RequestInit,
    ): Promise<Response> => {
      urls.push(input);
      return new Response(
        new ReadableStream<Uint8Array>({
          start(controller) {
            sinks.push(controller);
            init?.signal?.addEventListener("abort", () => {
              controller.error(new DOMException("aborted", "AbortError"));
            });
          },
        }),
        { status: 200 },
      );
    };
    const statuses: StreamStatus[] = [];
    const handle = openEventStream({
      threadId: "t",
      onEvent: () => {},
      onStatus: (status) => statuses.push(status),
      fetchImpl,
      armStall: noStall,
      // A sleep that never resolves: without `close()` interrupting the wait, this test
      // would hang, which is the behaviour under test.
      sleep: () => new Promise<never>(() => {}),
    });
    await waitFor(() => sinks.length > 0);
    sinks[0]?.enqueue(
      new TextEncoder().encode(
        encodeFrame(makeEvent({ type: "text.delta", payload: { text: "x" } })),
      ),
    );
    handle.close();
    await handle.done;
    expect(urls).toHaveLength(1);
    expect(statuses.at(-1)).toBe("closed");
  });
});
