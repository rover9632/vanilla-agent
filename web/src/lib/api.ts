/**
 * The service's HTTP face (§7's table, docs/plan.md T5.4).
 *
 * Everything here is transport: build the request, carry the two cookies, turn a
 * non-2xx into one typed failure, hand back the generated response type. No UI
 * state, no event knowledge — `lib/sse.ts` owns the stream and `lib/reduce.ts`
 * owns what the stream means.
 *
 * Two facts decide the shape of this file:
 *
 * 1. **Same-origin, always.** Requests go to `/api/v1/...` against *this* app and
 *    `next.config.ts`'s rewrite proxies them to the service. The session cookie is
 *    `SameSite=Lax` (§8.1), so a cross-origin base URL here would not fail loudly —
 *    it would arrive unauthenticated and every route would answer 401. There is
 *    deliberately no `baseUrl` option to get wrong.
 * 2. **The response types are generated, not hand-written** (T5.3): every return
 *    type below is imported from `@/types/generated/api`, and `make lint`'s
 *    `gen-ts-check` fails if that file no longer matches the server's pydantic
 *    models. So a renamed field is a codegen diff, not a runtime `undefined`.
 */

import type {
  ApiError,
  ApiErrorCode,
  ApiErrorEnvelope,
  AttachmentView,
  CancelRunResponse,
  CapabilitiesResponse,
  CreateThreadBody,
  InterruptPage,
  LoginBody,
  LoginResponse,
  LogoutResponse,
  MCPServerStatus,
  MeResponse,
  MessagePage,
  PasswordChangeBody,
  PasswordChangeResponse,
  PostMessageBody,
  RegisterBody,
  RegisterResponse,
  ResolveBody,
  ResolveResponse,
  RunAccepted,
  RunEventsPage,
  RunView,
  SteerAccepted,
  SteerBody,
  ThreadDetail,
  ThreadListResponse,
  ThreadView,
  WorkspaceFilePage,
  WorkspacePreview,
  WorkspaceResetView,
  WorkspaceStateView,
} from "@/types/generated/api";

/** §7's version prefix. The proxy rule in `next.config.ts` is keyed to this. */
export const API_PREFIX = "/api/v1";

/**
 * Mirror of `CSRF_COOKIE_NAME` / `CSRF_HEADER_NAME` in `app/auth/csrf.py`, and of
 * `X-Request-ID` in `app/core/logging.py`. Not generated: they are cookie and
 * header names, not fields of any wire model, so T5.3 has nothing to derive them
 * from. That makes this the one place where a server-side rename can go unnoticed
 * — the failure is never silent, though: the gate answers 403
 * `permission_denied` on every non-safe request, which is a loud first page load.
 */
export const CSRF_COOKIE_NAME = "vanilla_csrf";
export const CSRF_HEADER_NAME = "X-CSRF-Token";
export const REQUEST_ID_HEADER_NAME = "X-Request-ID";

/**
 * Methods that need no CSRF token (`core.csrf.SAFE_METHODS` — the same list the
 * gate uses, so the client never sends a token the server would ignore).
 */
const SAFE_METHODS: ReadonlySet<string> = new Set(["GET", "HEAD", "OPTIONS"]);

/**
 * A failure code is the server's `ApiErrorCode`, or one of three client-side
 * labels for "there was no envelope to read":
 *
 * - `network_error`: fetch itself rejected (service down, proxy dead, offline).
 *   `status` is 0 because no response exists.
 * - `http_error`: a real status with a body that is not §7's envelope — Starlette's
 *   own `{"detail": ...}` for an unmatched route or method (the generated types
 *   document exactly this case), or an HTML error page from a proxy.
 * - `malformed_response`: a 2xx whose body is not JSON, or not the shape the
 *   generated type claims. That is a contract break, and reporting it as one beats
 *   returning `undefined` and letting a renderer throw somewhere else.
 */
export type FailureCode =
  ApiErrorCode | "network_error" | "http_error" | "malformed_response";

export class ApiFailure extends Error {
  readonly status: number;
  readonly code: FailureCode;
  /** Envelope `request_id`, falling back to the `X-Request-ID` header: the id a
   *  log line is keyed by (§7's error envelope carries it for exactly this). */
  readonly requestId: string | null;
  readonly details: Record<string, unknown>;
  /** True when the server spoke §7's envelope language. False means the message
   *  is whatever we could scrape, so a UI should not present it as authoritative. */
  readonly fromEnvelope: boolean;

  constructor(init: {
    message: string;
    status: number;
    code: FailureCode;
    requestId?: string | null;
    details?: Record<string, unknown>;
    fromEnvelope?: boolean;
    cause?: unknown;
  }) {
    super(init.message, { cause: init.cause });
    this.name = "ApiFailure";
    this.status = init.status;
    this.code = init.code;
    this.requestId = init.requestId ?? null;
    this.details = init.details ?? {};
    this.fromEnvelope = init.fromEnvelope ?? false;
  }

  /**
   * The one thing every page needs to know about a failure: this session is not
   * usable, so send the user to /login rather than showing a message.
   *
   * Status *and* code, because both sides of that pair are load-bearing. A 401
   * from the session gate and an `unauthenticated` code from `/auth/me`'s
   * "session resolved but the user is gone" are the same user-visible event; a
   * 403 `permission_denied` from the CSRF gate is *not* (the session is fine, the
   * token is missing) and must not bounce a logged-in user back to the login page.
   */
  get unauthenticated(): boolean {
    return this.status === 401 || this.code === "unauthenticated";
  }
}

/** §7's envelope, narrowed from `unknown`. Never trusts a field's type. */
function asEnvelope(value: unknown): ApiError | null {
  if (typeof value !== "object" || value === null) return null;
  const error = (value as Partial<ApiErrorEnvelope>).error;
  if (typeof error !== "object" || error === null) return null;
  if (typeof error.code !== "string" || typeof error.message !== "string") {
    return null;
  }
  return error as ApiError;
}

/** `details` is `Record<string, unknown>` server-side; keep it as-is but never `null`. */
function asDetails(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null
    ? (value as Record<string, unknown>)
    : {};
}

/**
 * The double-submit token out of a raw `Cookie:`-shaped string (§8.3).
 *
 * Split from `csrfToken` so it is testable without a DOM: the interesting cases
 * are cookie parsing details (an empty value, a `=` inside a base64url token, a
 * cookie whose *name* merely starts with ours), not document access.
 *
 * An empty value means "cleared", which is what `logout` sets — reported as `null`
 * so a caller does not send an empty header the gate would reject as a mismatch.
 */
export function csrfTokenFromCookie(cookieHeader: string): string | null {
  for (const pair of cookieHeader.split(";")) {
    const eq = pair.indexOf("=");
    if (eq < 0) continue;
    if (pair.slice(0, eq).trim() !== CSRF_COOKIE_NAME) continue;
    const value = pair.slice(eq + 1).trim();
    if (value === "") return null;
    try {
      return decodeURIComponent(value);
    } catch {
      // A token we set is always URL-safe, so a stray `%` is a foreign cookie
      // jammed into the jar (or a truncation). Refuse it rather than guess: the
      // server's compare is exact, so sending a mangled value is a 403 anyway and
      // a 403 with a clear "no token" state is easier to diagnose.
      return null;
    }
  }
  return null;
}

/**
 * The same token from `document.cookie`. `null` means "this browser has never been
 * issued one", which is legal for the two CSRF-exempt calls and nothing else.
 *
 * Not HttpOnly by design (§8.3's mechanism is that the page *can* read this cookie
 * and cannot read the session bearer), so `document.cookie` is the only way to get
 * it — and the reason a cross-origin base URL would break here rather than at the
 * session cookie.
 */
export function csrfToken(): string | null {
  return typeof document === "undefined"
    ? null
    : csrfTokenFromCookie(document.cookie);
}

export type QueryValue = string | number | boolean | null | undefined;
export type Query = Record<string, QueryValue>;

/** `undefined`/`null` are "do not send this parameter", not "send an empty one":
 *  the server's own defaults (`after_seq=0`, `limit=50`) are what an absent
 *  parameter means, and `?after_seq=` would be a 422. */
export function withQuery(path: string, query?: Query): string {
  if (query === undefined) return path;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === null || value === undefined) continue;
    params.set(key, String(value));
  }
  const qs = params.toString();
  return qs === "" ? path : `${path}?${qs}`;
}

export type FetchLike = (
  input: string,
  init?: RequestInit,
) => Promise<Response>;

/** `fetch` rejects with an `AbortError` when its signal fires (a `DOMException` in browsers,
 *  sometimes a plain Error with the same name elsewhere). That is the caller stopping a
 *  request, not a service problem, and it must stay distinguishable from one. */
function isAbort(cause: unknown): boolean {
  return (
    typeof cause === "object" &&
    cause !== null &&
    (cause as { name?: string }).name === "AbortError"
  );
}

function asError(cause: unknown): Error {
  return cause instanceof Error ? cause : new Error(String(cause));
}

export interface RequestOptions {
  method?: string;
  /** JSON body. Sent only when defined — a body-less POST is a legal §7 call. */
  body?: unknown;
  query?: Query;
  signal?: AbortSignal;
  /** Injection seam for tests (the same reason `build_runtime` takes a
   *  `client_factory`): nothing in this module needs a live server. */
  fetchImpl?: FetchLike;
}

/**
 * One request, one parsed body, or one `ApiFailure`.
 *
 * `path` is API-relative (`/auth/me`); the prefix is added here so no caller can
 * forget it, and so the proxy rule has exactly one spelling to match.
 */
export async function requestJson<T>(
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  const method = options.method ?? "GET";
  const doFetch = options.fetchImpl ?? ((input, init) => fetch(input, init));
  const url = `${API_PREFIX}${path.startsWith("/") ? path : `/${path}`}`;
  const headers: Record<string, string> = { Accept: "application/json" };

  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  if (!SAFE_METHODS.has(method.toUpperCase())) {
    const token = csrfToken();
    if (token !== null) headers[CSRF_HEADER_NAME] = token;
  }

  let response: Response;
  try {
    response = await doFetch(withQuery(url, options.query), {
      method,
      headers,
      body:
        options.body === undefined ? undefined : JSON.stringify(options.body),
      // Explicit rather than relying on the default: the whole auth model is
      // cookie-borne, and "same-origin" is the value that keeps it that way if
      // someone later points this at an absolute URL.
      credentials: "same-origin",
      signal: options.signal,
    });
  } catch (cause) {
    // An abort is the caller's own doing (`signal` fired), not an outage. Rewrapping it as
    // "cannot reach the service" would turn a component unmount into a red banner, so it
    // propagates unchanged and callers that care can test for `AbortError`.
    if (options.signal?.aborted || isAbort(cause)) throw asError(cause);
    throw new ApiFailure({
      message: "cannot reach the service",
      status: 0,
      code: "network_error",
      cause,
    });
  }

  const requestId = response.headers.get(REQUEST_ID_HEADER_NAME);
  const text = await response.text();
  let parsed: unknown = null;
  let jsonOk = false;
  if (text !== "") {
    try {
      parsed = JSON.parse(text);
      jsonOk = true;
    } catch {
      jsonOk = false;
    }
  }

  if (!response.ok) {
    const envelope = jsonOk ? asEnvelope(parsed) : null;
    if (envelope !== null) {
      throw new ApiFailure({
        message: envelope.message,
        status: response.status,
        code: envelope.code,
        requestId: envelope.request_id ?? requestId,
        details: asDetails(envelope.details),
        fromEnvelope: true,
      });
    }
    // Starlette's `{"detail": ...}` (unmatched route/method) and any non-JSON body
    // land here. `detail` is scraped because it is at least the server's words;
    // `fromEnvelope: false` says the UI may not treat them as a coded reason.
    const detail =
      jsonOk && typeof (parsed as { detail?: unknown })?.detail === "string"
        ? (parsed as { detail: string }).detail
        : `${method} ${url} failed with ${response.status}`;
    throw new ApiFailure({
      message: detail,
      status: response.status,
      code: "http_error",
      requestId,
    });
  }

  if (!jsonOk) {
    throw new ApiFailure({
      message: "the service returned a body that is not JSON",
      status: response.status,
      code: "malformed_response",
      requestId,
    });
  }
  return parsed as T;
}

/**
 * An idempotency key for §7's `client_msg_id`: resubmitting the same text after a
 * reload returns the same `run_id` instead of starting a second run.
 *
 * NOT simply `crypto.randomUUID()`. That method exists only in a **secure context**
 * (HTTPS or `localhost`/`127.0.0.1`), and this app is routinely opened over a LAN IP on
 * plain HTTP — where `crypto.randomUUID` is `undefined`, so calling it throws and the
 * send dies before any request leaves the browser. `crypto.getRandomValues` is available
 * in insecure contexts too, so the fallback chain is: `randomUUID` → a UUIDv4 built from
 * `getRandomValues` → a non-secure `Math.random` id as a last resort. Uniqueness (not
 * cryptographic strength) is the contract here: a distinct send must get a distinct key;
 * the property that survives every branch.
 */
export function newClientMsgId(): string {
  const cryptoObj = globalThis.crypto;
  if (cryptoObj && typeof cryptoObj.randomUUID === "function") {
    return cryptoObj.randomUUID();
  }
  if (cryptoObj && typeof cryptoObj.getRandomValues === "function") {
    const bytes = cryptoObj.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40; // version 4
    bytes[8] = (bytes[8] & 0x3f) | 0x80; // variant 10xx
    const hex = [...bytes].map((b) => b.toString(16).padStart(2, "0"));
    return (
      `${hex.slice(0, 4).join("")}-${hex.slice(4, 6).join("")}-` +
      `${hex.slice(6, 8).join("")}-${hex.slice(8, 10).join("")}-` +
      `${hex.slice(10, 16).join("")}`
    );
  }
  // No WebCrypto at all (exotic embedder). Math.random is not collision-safe in bulk,
  // but "two sends occasionally share a key" is far better than "send never works", and
  // the idempotency it guards is a per-submit safety net, not a hard uniqueness contract.
  const rand = () => Math.floor(Math.random() * 0x1_0000).toString(16);
  return `${Date.now().toString(16)}-${rand()}${rand()}-${rand()}${rand()}`;
}

// —— /auth/* ————————————————————————————————————————————————————————————————

export function getMe(options?: RequestOptions): Promise<MeResponse> {
  return requestJson<MeResponse>("/auth/me", { ...options, method: "GET" });
}

/** Exempt from the CSRF gate (§8.3), and the point where the token is minted. */
export function login(
  body: LoginBody,
  options?: RequestOptions,
): Promise<LoginResponse> {
  return requestJson<LoginResponse>("/auth/login", {
    ...options,
    method: "POST",
    body,
  });
}

/** Open registration (§8.11), also CSRF-exempt. 201 and deliberately no session. */
export function register(
  body: RegisterBody,
  options?: RequestOptions,
): Promise<RegisterResponse> {
  return requestJson<RegisterResponse>("/auth/register", {
    ...options,
    method: "POST",
    body,
  });
}

export function logout(options?: RequestOptions): Promise<LogoutResponse> {
  return requestJson<LogoutResponse>("/auth/logout", {
    ...options,
    method: "POST",
  });
}

export function changePassword(
  body: PasswordChangeBody,
  options?: RequestOptions,
): Promise<PasswordChangeResponse> {
  return requestJson<PasswordChangeResponse>("/auth/password", {
    ...options,
    method: "POST",
    body,
  });
}

// —— threads / messages —————————————————————————————————————————————————————

export function createThread(
  body: CreateThreadBody = {},
  options?: RequestOptions,
): Promise<ThreadView> {
  return requestJson<ThreadView>("/threads", {
    ...options,
    method: "POST",
    body,
  });
}

export function listThreads(
  query?: Query,
  options?: RequestOptions,
): Promise<ThreadListResponse> {
  return requestJson<ThreadListResponse>("/threads", { ...options, query });
}

export function getThread(
  threadId: string,
  query?: Query,
  options?: RequestOptions,
): Promise<ThreadDetail> {
  return requestJson<ThreadDetail>(`/threads/${encodeURIComponent(threadId)}`, {
    ...options,
    query,
  });
}

export function listMessages(
  threadId: string,
  query?: Query,
  options?: RequestOptions,
): Promise<MessagePage> {
  return requestJson<MessagePage>(
    `/threads/${encodeURIComponent(threadId)}/messages`,
    { ...options, query },
  );
}

/** The address of one attachment's bytes (§7's read twin, T14.3). Usable as an
 *  `<img src>` as-is: same-origin, cookie-authenticated, and served with
 *  `Content-Disposition: attachment` so a browser never renders a stored type
 *  inline on its own authority. */
export function attachmentUrl(threadId: string, attachmentId: string): string {
  return `${API_PREFIX}/threads/${encodeURIComponent(threadId)}/attachments/${encodeURIComponent(attachmentId)}`;
}

/**
 * One staged upload (T14.3's `POST /threads/{id}/attachments`).
 *
 * XHR rather than `fetch` on purpose: upload *progress* is the only thing the
 * chip row can honestly show for a multi-megabyte file on a slow link, and
 * `fetch` has no upload progress event. Everything else mirrors
 * {@link requestJson}: the CSRF header for a non-safe method, same-origin
 * credentials, §7's envelope parsed into one typed {@link ApiFailure}.
 *
 * `FormData` sets its own multipart boundary — a hand-written `Content-Type`
 * here would break the body, so headers are exactly two.
 */
export function uploadAttachment(
  threadId: string,
  file: File,
  onProgress?: (fraction: number) => void,
): Promise<AttachmentView> {
  return new Promise<AttachmentView>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const url = `${API_PREFIX}/threads/${encodeURIComponent(threadId)}/attachments`;
    xhr.open("POST", url);
    xhr.withCredentials = true; // same-origin; the session cookie rides along
    const token = csrfToken();
    if (token !== null) xhr.setRequestHeader(CSRF_HEADER_NAME, token);
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && onProgress !== undefined) {
        onProgress(event.loaded / event.total);
      }
    };
    xhr.onload = () => {
      const requestId = xhr.getResponseHeader(REQUEST_ID_HEADER_NAME);
      let parsed: unknown = null;
      let jsonOk = false;
      if (xhr.responseText !== "") {
        try {
          parsed = JSON.parse(xhr.responseText);
          jsonOk = true;
        } catch {
          jsonOk = false;
        }
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        if (!jsonOk || typeof parsed !== "object" || parsed === null) {
          reject(
            new ApiFailure({
              message: "the service returned a body that is not JSON",
              status: xhr.status,
              code: "malformed_response",
              requestId,
            }),
          );
          return;
        }
        resolve(parsed as AttachmentView);
        return;
      }
      const envelope = jsonOk ? asEnvelope(parsed) : null;
      if (envelope !== null) {
        reject(
          new ApiFailure({
            message: envelope.message,
            status: xhr.status,
            code: envelope.code,
            requestId: envelope.request_id ?? requestId,
            details: asDetails(envelope.details),
            fromEnvelope: true,
          }),
        );
        return;
      }
      reject(
        new ApiFailure({
          message: `POST ${url} failed with ${xhr.status}`,
          status: xhr.status,
          code: "http_error",
          requestId,
        }),
      );
    };
    xhr.onerror = () => {
      reject(
        new ApiFailure({
          message: "cannot reach the service",
          status: 0,
          code: "network_error",
        }),
      );
    };
    const form = new FormData();
    form.append("file", file);
    xhr.send(form);
  });
}

/** 202 + the run, not the answer: §7's run lifecycle is decoupled from the
 *  request, which is what lets a reload reattach to a live run. */
export function postMessage(
  threadId: string,
  body: PostMessageBody,
  options?: RequestOptions,
): Promise<RunAccepted> {
  return requestJson<RunAccepted>(
    `/threads/${encodeURIComponent(threadId)}/messages`,
    {
      ...options,
      method: "POST",
      body,
    },
  );
}

/**
 * 202 + the row, not the reading: §7's `/threads/{id}/steer` (T8.6).
 *
 * The note is stored against whichever run the thread has live, which is why the body names a
 * **thread** and never a run — a stale tab cannot queue instructions into a run that has
 * already ended, and the response's `run_id` is how the panel learns which run it joined.
 *
 * `run_status` is the field the composer needs to be honest about timing. `running` means the
 * next turn reads the note; `awaiting_input` means an approval is open and the note is read
 * *after* that answer, because a user row may not be placed between a tool call and its
 * result. Saying "queued" in both cases would be the polite lie this API exists to avoid.
 *
 * The refusals are branchable by `details.reason`: `no_active_run` (the run just ended — send
 * it as a message instead), `steer_queue_full` (this run has notes waiting), and
 * `duplicate_client_msg_id` (the key was spent on another row).
 */
export function steerThread(
  threadId: string,
  body: SteerBody,
  options?: RequestOptions,
): Promise<SteerAccepted> {
  return requestJson<SteerAccepted>(
    `/threads/${encodeURIComponent(threadId)}/steer`,
    { ...options, method: "POST", body },
  );
}

// —— runs ———————————————————————————————————————————————————————————————————

export function getRun(
  runId: string,
  options?: RequestOptions,
): Promise<RunView> {
  return requestJson<RunView>(`/runs/${encodeURIComponent(runId)}`, options);
}

/** Run-local paging by `seq` (the thread stream pages by `cursor`) — §7. */
export function getRunEvents(
  runId: string,
  query?: Query,
  options?: RequestOptions,
): Promise<RunEventsPage> {
  return requestJson<RunEventsPage>(
    `/runs/${encodeURIComponent(runId)}/events`,
    {
      ...options,
      query,
    },
  );
}

/** Idempotent by contract (§7): repeated calls are all 200, and the response separates the
 *  row's facts (`status`/`cancel_requested`/`already_terminal`) from what *this* call did
 *  (`requested`/`interrupted`) — a terminal row is written before its task ends, so the two
 *  can legitimately disagree. */
export function cancelRun(
  runId: string,
  options?: RequestOptions,
): Promise<CancelRunResponse> {
  return requestJson<CancelRunResponse>(
    `/runs/${encodeURIComponent(runId)}/cancel`,
    { ...options, method: "POST" },
  );
}

// —— interrupts (HITL) —————————————————————————————————————————————————————————

/**
 * The waiting queue a badge counts (§7's `/interrupts` pair, T8.2).
 *
 * Scoped by the service to the caller's runs (`?status=pending` is the filter the
 * card tray and the badge both use), and deliberately *not* filtered by thread —
 * there is no thread parameter. A thread-local card therefore intersects this page
 * against the run ids the panel already knows (`lib/interrupts.ts`), which is exact
 * because ids are: a run belongs to one thread and the stream/history name its run.
 *
 * `truncated` is "there may be more", never a total: the queue is answered *while* it
 * is being read, so a count would be a promise the server cannot keep.
 */
export function listInterrupts(
  query?: Query,
  options?: RequestOptions,
): Promise<InterruptPage> {
  return requestJson<InterruptPage>("/interrupts", { ...options, query });
}

/**
 * The one write that answers a wait — and the only door into the service's session
 * grant store (§7's `POST /interrupts/{iid}/resolve`).
 *
 * Two asymmetries carry the security argument, so `ResolveBody` stays exactly §7's
 * shape: the body has **no pattern and no mode** field of its own (`response` is the
 * kind's own payload, whose fields are declared by the row's prompt), and the
 * response separates the three real outcomes (`delivered`: a task in this process
 * woke, the run was rebuilt after a restart, or the answer merely became durable)
 * instead of collapsing them into one "success".
 */
export function resolveInterrupt(
  interruptId: string,
  body: ResolveBody,
  options?: RequestOptions,
): Promise<ResolveResponse> {
  return requestJson<ResolveResponse>(
    `/interrupts/${encodeURIComponent(interruptId)}/resolve`,
    { ...options, method: "POST", body },
  );
}

// —— capability / diagnostics ————————————————————————————————————————————————

/** §7's user-facing capability view: names and descriptions only — no config source hashes,
 *  no MCP command lines, no hook matchers. T5.5 renders this and must not reconstruct what
 *  the service deliberately omits. */
export function getCapabilities(
  options?: RequestOptions,
): Promise<CapabilitiesResponse> {
  return requestJson<CapabilitiesResponse>("/capabilities", options);
}

export function getMcpStatus(
  options?: RequestOptions,
): Promise<MCPServerStatus[]> {
  return requestJson<MCPServerStatus[]>("/mcp/status", options);
}

/* --- workspace browse (M17 §7, T17.3–T17.6 endpoints) --------------------- */

/** Sandbox posture + workspace-root existence for the /workspace page header.
 *  Every field is the server's; the page renders named fields only (§7). */
export function getWorkspaceState(
  options?: RequestOptions,
): Promise<WorkspaceStateView> {
  return requestJson<WorkspaceStateView>("/workspaces/current", options);
}

/** One directory page (lazy tree). `query` carries `path`/`cursor`/`limit`;
 *  the caller passes the workspace-relative spelling, this layer only encodes. */
export function listWorkspaceFiles(
  query: Query,
  options?: RequestOptions,
): Promise<WorkspaceFilePage> {
  return requestJson<WorkspaceFilePage>("/workspaces/current/files", {
    ...options,
    query,
  });
}

/** Text/image/binary triage of one file. A 413 (over the text cap) arrives as an
 *  `ApiFailure` the pane renders as a download card — never a truncated lie. */
export function getWorkspacePreview(
  path: string,
  options?: RequestOptions,
): Promise<WorkspacePreview> {
  return requestJson<WorkspacePreview>("/workspaces/current/preview", {
    ...options,
    query: { path },
  });
}

/** The address of one file's bytes (T17.5's `/file`). Same-origin and
 *  cookie-authenticated like `attachmentUrl`, usable as an `<img src>` — the
 *  server always sends `Content-Disposition: attachment`, which an `<img>`
 *  obeys without refusing, while a direct navigation downloads rather than
 *  rendering (the stored-XSS guard, §8.6). */
export function workspaceFileUrl(path: string): string {
  return `${API_PREFIX}/workspaces/current/file?path=${encodeURIComponent(path)}`;
}

/** Reset: stop the container, sweep the files (attachments survive). A
 *  non-safe method, so it rides the double-submit CSRF header (§8.3). */
export function resetWorkspace(
  options?: RequestOptions,
): Promise<WorkspaceResetView> {
  return requestJson<WorkspaceResetView>("/workspaces/current/reset", {
    ...options,
    method: "POST",
  });
}
