/**
 * Transport tests for `lib/api.ts` (docs/plan.md §7's error envelope, §8.3's CSRF).
 *
 * The interesting behaviour here is all in the failure paths: a UI that cannot tell a
 * 401 from a 403 from an unreachable service is a UI that logs people out when the
 * server restarts.
 */

import { afterEach, describe, expect, it, vi } from "vitest";

import {
  API_PREFIX,
  ApiFailure,
  CSRF_HEADER_NAME,
  attachmentUrl,
  cancelRun,
  csrfTokenFromCookie,
  getMe,
  getThread,
  listMessages,
  listInterrupts,
  login,
  postMessage,
  requestJson,
  resolveInterrupt,
  steerThread,
  newClientMsgId,
  uploadAttachment,
  withQuery,
  getWorkspaceState,
  listWorkspaceFiles,
  getWorkspacePreview,
  resetWorkspace,
  workspaceFileUrl,
} from "@/lib/api";
import { fakeFetch, fakeHtmlResponse, fakeJsonResponse } from "@/lib/testing";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("steering a live run (§7's /steer, T8.6)", () => {
  it("posts the note to the thread, not to a run", async () => {
    // The path is the contract: the caller names a thread and the server decides which run
    // was live. A client-side run id would let a stale tab queue instructions into a run
    // that has already ended.
    const { fetchImpl, urls } = fakeFetch([
      fakeJsonResponse({
        run_id: "r1",
        thread_id: "t1",
        message_id: "m1",
        seq: 7,
        run_status: "awaiting_input",
        replayed: false,
      }),
    ]);
    const accepted = await steerThread(
      "t1",
      { content: "use v2", client_msg_id: "c1" },
      { fetchImpl },
    );
    expect(urls[0]).toBe(`${API_PREFIX}/threads/t1/steer`);
    expect(accepted.run_status).toBe("awaiting_input");
    expect(accepted.message_id).toBe("m1");
  });

  it("escapes a thread id in the path", async () => {
    const { fetchImpl, urls } = fakeFetch([fakeJsonResponse({})]);
    await steerThread("a/b", { content: "x" }, { fetchImpl });
    expect(urls[0]).toBe(`${API_PREFIX}/threads/a%2Fb/steer`);
  });

  it("surfaces the refusal reason the panel branches on", async () => {
    // `no_active_run` is the case the composer turns into a normal send, so the detail has to
    // survive into ApiFailure rather than be flattened into the message text.
    vi.stubGlobal("document", { cookie: "vanilla_csrf=tok" });
    const { fetchImpl } = fakeFetch([
      fakeJsonResponse(
        {
          error: {
            code: "conflict",
            message: "this thread has no run in progress to steer",
            request_id: null,
            details: {
              reason: "no_active_run",
              use_instead: "POST /threads/t1/messages",
            },
          },
        },
        409,
      ),
    ]);
    const failure = await steerThread(
      "t1",
      { content: "x" },
      { fetchImpl },
    ).catch((error: unknown) => error);
    expect(failure).toBeInstanceOf(ApiFailure);
    const api = failure as ApiFailure;
    expect(api.status).toBe(409);
    expect(api.details["reason"]).toBe("no_active_run");
  });
});

describe("csrfTokenFromCookie", () => {
  it("reads the double-submit token", () => {
    expect(csrfTokenFromCookie("vanilla_csrf=abc123")).toBe("abc123");
    expect(csrfTokenFromCookie("other=1; vanilla_csrf=abc123; another=2")).toBe(
      "abc123",
    );
  });

  it("reports a cleared cookie as no token", () => {
    // `logout` blanks it (§8.3); sending the empty value back would be a mismatch the
    // server has to reject anyway, and a 403 with a token is harder to read than one
    // without.
    expect(csrfTokenFromCookie("vanilla_csrf=")).toBeNull();
    expect(csrfTokenFromCookie("vanilla_session=x")).toBeNull();
    expect(csrfTokenFromCookie("")).toBeNull();
  });

  it("does not match a cookie whose name merely starts with ours", () => {
    expect(csrfTokenFromCookie("vanilla_csrf_x=nope; vanilla_csrf=yes")).toBe(
      "yes",
    );
    expect(csrfTokenFromCookie("vanilla_csrf_x=nope")).toBeNull();
  });

  it("percent-decodes and refuses a mangled value", () => {
    expect(csrfTokenFromCookie("vanilla_csrf=a%3Db")).toBe("a=b");
    expect(csrfTokenFromCookie("vanilla_csrf=100%zz")).toBeNull();
  });
});

describe("withQuery", () => {
  it("omits null and undefined instead of sending empty parameters", () => {
    // `?after_seq=` would be a 422 where an absent key means "the server's default".
    expect(
      withQuery("/threads/t/messages", { after_seq: null, limit: undefined }),
    ).toBe("/threads/t/messages");
    expect(withQuery("/runs/r/events", { after_seq: 0, limit: 5 })).toBe(
      "/runs/r/events?after_seq=0&limit=5",
    );
  });

  it("encodes values", () => {
    expect(withQuery("/threads", { cursor: "a=b&c" })).toBe(
      "/threads?cursor=a%3Db%26c",
    );
  });
});

describe("requestJson", () => {
  it("prefixes the path and returns the parsed body", async () => {
    const { fetchImpl, urls, inits } = fakeFetch([
      fakeJsonResponse({ user: {}, session_expires_at: "x" }),
    ]);
    await getMe({ fetchImpl });
    expect(urls).toEqual([`${API_PREFIX}/auth/me`]);
    expect(inits[0]?.method).toBe("GET");
    expect(inits[0]?.credentials).toBe("same-origin");
  });

  it("percent-encodes a path segment", async () => {
    const { fetchImpl, urls } = fakeFetch([
      fakeJsonResponse({ messages: [], next_after_seq: null }),
    ]);
    await listMessages("t/1", { after_seq: 3 }, { fetchImpl });
    expect(urls[0]).toBe(`${API_PREFIX}/threads/t%2F1/messages?after_seq=3`);
  });

  it("sends no CSRF header on a safe method", async () => {
    vi.stubGlobal("document", { cookie: "vanilla_csrf=tok" });
    const { fetchImpl, inits } = fakeFetch([
      fakeJsonResponse({ threads: [], next_cursor: null }),
    ]);
    await requestJson("/threads", { fetchImpl });
    expect(inits[0]?.headers).not.toHaveProperty(CSRF_HEADER_NAME);
  });

  it("mirrors the cookie into the header on a non-safe method", async () => {
    vi.stubGlobal("document", { cookie: "vanilla_csrf=tok" });
    const { fetchImpl, inits } = fakeFetch([fakeJsonResponse({ run_id: "r" })]);
    await postMessage(
      "t1",
      { content: "hi", client_msg_id: "c1" },
      { fetchImpl },
    );
    const headers = inits[0]?.headers as Record<string, string>;
    expect(headers[CSRF_HEADER_NAME]).toBe("tok");
    expect(headers["Content-Type"]).toBe("application/json");
    expect(inits[0]?.method).toBe("POST");
    expect(JSON.parse(inits[0]?.body as string)).toEqual({
      content: "hi",
      client_msg_id: "c1",
    });
  });

  it("sends no header when no token was ever issued", async () => {
    // Legal for the two §8.3 exemptions; the login form is the first call a fresh
    // browser makes, and demanding a token there is the deadlock the carve-out exists
    // to avoid.
    const { fetchImpl, inits } = fakeFetch([fakeJsonResponse({ user: {} })]);
    await login({ email: "a@b.c", password: "x" }, { fetchImpl });
    expect(inits[0]?.headers).not.toHaveProperty(CSRF_HEADER_NAME);
  });

  it("turns the §7 envelope into a typed failure", async () => {
    const { fetchImpl } = fakeFetch([
      fakeJsonResponse(
        {
          error: {
            code: "conflict",
            message: "thread already has an active run",
            request_id: "rid-1",
            details: { run_id: "r1" },
          },
        },
        409,
      ),
    ]);
    await expect(cancelRun("r1", { fetchImpl })).rejects.toMatchObject({
      name: "ApiFailure",
      status: 409,
      code: "conflict",
      requestId: "rid-1",
      details: { run_id: "r1" },
      fromEnvelope: true,
    });
  });

  it("falls back to the response header for the request id", async () => {
    const { fetchImpl } = fakeFetch([
      fakeJsonResponse(
        {
          error: {
            code: "not_found",
            message: "no such thread",
            request_id: null,
          },
        },
        404,
        { "X-Request-ID": "hdr-9" },
      ),
    ]);
    const failure = await getThread("t9", undefined, { fetchImpl }).catch(
      (error) => error,
    );
    expect(failure).toBeInstanceOf(ApiFailure);
    expect((failure as ApiFailure).requestId).toBe("hdr-9");
    expect((failure as ApiFailure).code).toBe("not_found");
  });

  it("labels a non-envelope body as an http_error", async () => {
    // Starlette's own `{"detail": ...}` for an unmatched route or method is documented
    // as such in the generated types; it is the server's words but not a coded reason.
    const { fetchImpl } = fakeFetch([
      fakeJsonResponse({ detail: "Method Not Allowed" }, 405),
    ]);
    const failure = await getMe({ fetchImpl }).catch((error) => error);
    expect((failure as ApiFailure).code).toBe("http_error");
    expect((failure as ApiFailure).message).toBe("Method Not Allowed");
    expect((failure as ApiFailure).fromEnvelope).toBe(false);
    expect((failure as ApiFailure).unauthenticated).toBe(false);
  });

  it("reports an HTML error page without pretending it is JSON", async () => {
    const { fetchImpl } = fakeFetch([
      fakeHtmlResponse("<html>502</html>", 502),
    ]);
    const failure = await getMe({ fetchImpl }).catch((error) => error);
    expect((failure as ApiFailure).code).toBe("http_error");
    expect((failure as ApiFailure).status).toBe(502);
  });

  it("calls a 2xx non-JSON body a contract break", async () => {
    const { fetchImpl } = fakeFetch([fakeHtmlResponse("<html>ok</html>", 200)]);
    const failure = await getMe({ fetchImpl }).catch((error) => error);
    expect((failure as ApiFailure).code).toBe("malformed_response");
  });

  it("calls an unreachable service a network_error with status 0", async () => {
    const fetchImpl = async (): Promise<Response> => {
      throw new TypeError("fetch failed");
    };
    const failure = await getMe({ fetchImpl }).catch((error) => error);
    expect((failure as ApiFailure).code).toBe("network_error");
    expect((failure as ApiFailure).status).toBe(0);
    expect((failure as ApiFailure).cause).toBeInstanceOf(TypeError);
  });

  it("lets an abort through instead of calling it an outage", async () => {
    // A component unmounting mid-request must not become a red "cannot reach the service"
    // banner: the caller stopped the request, not the network.
    const controller = new AbortController();
    const fetchImpl = async (): Promise<Response> => {
      controller.abort();
      throw new DOMException("aborted", "AbortError");
    };
    await expect(
      getMe({ fetchImpl, signal: controller.signal }),
    ).rejects.toMatchObject({ name: "AbortError" });
    const failure = await getMe({ fetchImpl, signal: controller.signal }).catch(
      (error) => error,
    );
    expect(failure).not.toBeInstanceOf(ApiFailure);
  });

  it("distinguishes 401 from 403", async () => {
    const unauthenticated = await getMe({
      fetchImpl: fakeFetch([
        fakeJsonResponse(
          {
            error: {
              code: "unauthenticated",
              message: "authentication required",
              request_id: null,
            },
          },
          401,
        ),
      ]).fetchImpl,
    }).catch((error) => error);
    const forbidden = await getMe({
      fetchImpl: fakeFetch([
        fakeJsonResponse(
          {
            error: {
              code: "permission_denied",
              message: "csrf token mismatch",
              request_id: null,
            },
          },
          403,
        ),
      ]).fetchImpl,
    }).catch((error) => error);
    // The login redirect keys on this: a missing CSRF token means "your session is
    // fine, re-issue the token", and bouncing to /login would lose the draft.
    expect((unauthenticated as ApiFailure).unauthenticated).toBe(true);
    expect((forbidden as ApiFailure).unauthenticated).toBe(false);
  });

  it("reads an empty 2xx body as a malformed response rather than undefined", async () => {
    const { fetchImpl } = fakeFetch([new Response("", { status: 200 })]);
    const failure = await getMe({ fetchImpl }).catch((error) => error);
    expect((failure as ApiFailure).code).toBe("malformed_response");
  });
});

// — newClientMsgId: the secure-context fallback chain —
//
// The regression this pins: `crypto.randomUUID()` is undefined over plain HTTP on a LAN
// IP (not a secure context), so a send that called it directly threw before any request
// left the browser. The fallbacks must keep working there.
describe("newClientMsgId", () => {
  const UUID_RE =
    /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

  it("uses crypto.randomUUID when present", () => {
    vi.stubGlobal("crypto", { randomUUID: () => "fixed-uuid-value" });
    expect(newClientMsgId()).toBe("fixed-uuid-value");
  });

  it("builds a UUIDv4 from getRandomValues when randomUUID is absent", () => {
    // Mirrors a LAN-IP insecure context: getRandomValues exists, randomUUID does not.
    const bytes = new Uint8Array(16).fill(0xab);
    vi.stubGlobal("crypto", {
      getRandomValues: (arr: Uint8Array) => {
        arr.set(bytes);
        return arr;
      },
    });
    const id = newClientMsgId();
    // version nibble 4 and variant nibble 8/9/a/b are forced by the code, not the input
    expect(id).toMatch(UUID_RE);
    expect(id).toBe("abababab-abab-4bab-abab-abababababab");
  });

  it("produces distinct ids across calls (counter-backed getRandomValues)", () => {
    let n = 0;
    vi.stubGlobal("crypto", {
      getRandomValues: (arr: Uint8Array) => {
        for (let i = 0; i < arr.length; i++) arr[i] = (n + i) & 0xff;
        n += 1;
        return arr;
      },
    });
    expect(newClientMsgId()).not.toBe(newClientMsgId());
  });

  it("degrades to a non-throwing id when WebCrypto is absent entirely", () => {
    vi.stubGlobal("crypto", undefined);
    const id = newClientMsgId();
    expect(typeof id).toBe("string");
    expect(id.length).toBeGreaterThan(0);
  });
});

describe("the /interrupts pair (T8.5)", () => {
  it("reads the pending queue with the status filter the badge needs", async () => {
    const { fetchImpl, urls } = fakeFetch([
      fakeJsonResponse({ interrupts: [], truncated: false }),
    ]);
    await listInterrupts({ status: "pending" }, { fetchImpl });
    expect(urls).toEqual([`${API_PREFIX}/interrupts?status=pending`]);
  });

  it("omits an unset filter instead of sending an empty one", async () => {
    // `?status=` is a 422 server-side (`Literal[...] | None`), where an absent key means
    // "every status" — the same rule `withQuery` exists for.
    const { fetchImpl, urls } = fakeFetch([
      fakeJsonResponse({ interrupts: [], truncated: false }),
    ]);
    await listInterrupts(undefined, { fetchImpl });
    expect(urls).toEqual([`${API_PREFIX}/interrupts`]);
  });

  it("posts an answer as §7's body, with the CSRF header", async () => {
    vi.stubGlobal("document", {
      cookie: `${CSRF_HEADER_NAME.toLowerCase()}=nope; vanilla_csrf=tok123`,
    });
    const { fetchImpl, urls, inits } = fakeFetch([
      fakeJsonResponse({
        interrupt: {},
        delivered: "waiter",
        resume_reason: null,
        resumed_calls: 0,
      }),
    ]);
    await resolveInterrupt(
      "int/1",
      { response: { decision: "allow" }, scope: "session" },
      { fetchImpl },
    );
    // The id is a path segment, so it is encoded: an id containing `/` must not address a
    // different route.
    expect(urls).toEqual([`${API_PREFIX}/interrupts/int%2F1/resolve`]);
    expect(inits[0]?.method).toBe("POST");
    expect(inits[0]?.headers).toMatchObject({ [CSRF_HEADER_NAME]: "tok123" });
    expect(JSON.parse(String(inits[0]?.body))).toEqual({
      response: { decision: "allow" },
      scope: "session",
    });
  });
});

// —— attachments (T14.8) ————————————————————————————————————————————————————————

describe("attachment transport (T14.3/T14.8)", () => {
  it("attachmentUrl is thread-scoped and percent-encoded", () => {
    expect(attachmentUrl("t 1", "a/1")).toBe(
      "/api/v1/threads/t%201/attachments/a%2F1",
    );
  });

  /** The minimal XHR surface `uploadAttachment` uses: open/setRequestHeader/
   *  send + the three callbacks, with `respond`/`fail` as the test's control
   *  panel (progress events fired by hand). */
  class FakeXHR {
    static last: FakeXHR | null = null;
    method = "";
    url = "";
    headers: Record<string, string> = {};
    withCredentials = false;
    status = 0;
    responseText = "";
    body: FormData | null = null;
    upload: {
      onprogress:
        | ((event: {
            lengthComputable: boolean;
            loaded: number;
            total: number;
          }) => void)
        | null;
    } = { onprogress: null };
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;

    constructor() {
      FakeXHR.last = this;
    }
    open(method: string, url: string): void {
      this.method = method;
      this.url = url;
    }
    setRequestHeader(key: string, value: string): void {
      this.headers[key] = value;
    }
    getResponseHeader(): string | null {
      return null;
    }
    send(body: FormData): void {
      this.body = body;
    }
    respond(status: number, body: string): void {
      this.status = status;
      this.responseText = body;
      this.onload?.();
    }
    fail(): void {
      this.onerror?.();
    }
  }

  const VIEW = JSON.stringify({
    attachment_id: "a-1",
    thread_id: "t-1",
    display_name: "pic.png",
    media_type: "image/png",
    size: 6,
    workdir_path: "attachments/t-1/a-1/pic.png",
  });

  it("posts multipart to the thread endpoint and reports progress", async () => {
    vi.stubGlobal("XMLHttpRequest", FakeXHR);
    const progress: number[] = [];
    const promise = uploadAttachment(
      "t-1",
      new File(["pixels"], "pic.png", { type: "image/png" }),
      (fraction) => progress.push(fraction),
    );
    const xhr = FakeXHR.last;
    expect(xhr).not.toBeNull();
    expect(xhr!.method).toBe("POST");
    expect(xhr!.url).toBe("/api/v1/threads/t-1/attachments");
    // FormData carries the file under the endpoint's field name, and no
    // hand-written Content-Type was set (the boundary belongs to FormData).
    const file = xhr!.body?.get("file");
    expect(file).toBeInstanceOf(File);
    expect((file as File).name).toBe("pic.png");
    expect(xhr!.headers["Content-Type"]).toBeUndefined();

    xhr!.upload.onprogress?.({ lengthComputable: true, loaded: 3, total: 6 });
    xhr!.upload.onprogress?.({ lengthComputable: true, loaded: 6, total: 6 });
    expect(progress).toEqual([0.5, 1]);

    xhr!.respond(201, VIEW);
    await expect(promise).resolves.toMatchObject({ attachment_id: "a-1" });
  });

  it("turns the 413 envelope into a typed ApiFailure", async () => {
    vi.stubGlobal("XMLHttpRequest", FakeXHR);
    const promise = uploadAttachment("t-1", new File(["x"], "f.bin"));
    FakeXHR.last!.respond(
      413,
      JSON.stringify({
        error: {
          code: "payload_too_large",
          message: "attachment exceeds the upload size limit",
          request_id: "rid-1",
          details: { max_bytes: 8, given_bytes: 9 },
        },
      }),
    );
    const failure = await promise.then(
      () => null,
      (cause: unknown) => cause as ApiFailure,
    );
    expect(failure).toBeInstanceOf(ApiFailure);
    expect(failure!.status).toBe(413);
    expect(failure!.code).toBe("payload_too_large");
    expect(failure!.details["max_bytes"]).toBe(8);
    expect(failure!.fromEnvelope).toBe(true);
  });

  it("reports an unreachable service as network_error", async () => {
    vi.stubGlobal("XMLHttpRequest", FakeXHR);
    const promise = uploadAttachment("t-1", new File(["x"], "f.bin"));
    FakeXHR.last!.fail();
    await expect(promise).rejects.toMatchObject({
      code: "network_error",
      status: 0,
    });
  });
});

describe("workspace transport (M17 §7, T17.7)", () => {
  it("workspaceFileUrl is same-origin and percent-encodes the path", () => {
    expect(workspaceFileUrl("notes/a b.md")).toBe(
      "/api/v1/workspaces/current/file?path=notes%2Fa%20b.md",
    );
    // A `..` spelling still reaches the server encoded; the door there is the
    // server's containment, this layer only guarantees a well-formed query.
    expect(workspaceFileUrl("../x")).toContain("path=..%2Fx");
  });

  it("getWorkspaceState hits the current-workspace route", async () => {
    const { fetchImpl, urls } = fakeFetch([
      fakeJsonResponse({
        sandbox: "disabled",
        image: "img",
        network_mode: "none",
        container_ref: null,
        idle_ttl_s: 900,
        max_live_containers: 8,
        root_exists: false,
      }),
    ]);
    const view = await getWorkspaceState({ fetchImpl });
    expect(urls[0]).toBe(`${API_PREFIX}/workspaces/current`);
    expect(view.sandbox).toBe("disabled");
  });

  it("listWorkspaceFiles passes path/cursor/limit as query", async () => {
    const { fetchImpl, urls } = fakeFetch([
      fakeJsonResponse({ path: ".", entries: [], next_cursor: null }),
    ]);
    await listWorkspaceFiles(
      { path: "notes", cursor: "c1", limit: 200 },
      { fetchImpl },
    );
    expect(urls[0]).toContain("/workspaces/current/files?");
    expect(urls[0]).toContain("path=notes");
    expect(urls[0]).toContain("cursor=c1");
    expect(urls[0]).toContain("limit=200");
  });

  it("getWorkspacePreview sends the path as a query value", async () => {
    const { fetchImpl, urls } = fakeFetch([
      fakeJsonResponse({
        path: "a.txt",
        kind: "text",
        media_type: "text/plain",
        size: 2,
        mtime: null,
        text: "hi",
      }),
    ]);
    const out = await getWorkspacePreview("a.txt", { fetchImpl });
    expect(urls[0]).toContain("/workspaces/current/preview?path=a.txt");
    expect(out.text).toBe("hi");
  });

  it("resetWorkspace POSTs with the CSRF header (unsafe method)", async () => {
    vi.stubGlobal("document", { cookie: "vanilla_csrf=wstok" });
    const { fetchImpl, urls, inits } = fakeFetch([
      fakeJsonResponse({
        removed_entries: 3,
        container: "stopped",
        kept: ["attachments"],
      }),
    ]);
    const out = await resetWorkspace({ fetchImpl });
    expect(urls[0]).toBe(`${API_PREFIX}/workspaces/current/reset`);
    expect(inits[0]?.method).toBe("POST");
    expect(
      (inits[0]?.headers as Record<string, string>)[CSRF_HEADER_NAME],
    ).toBe("wstok");
    expect(out.kept).toEqual(["attachments"]);
  });
});
