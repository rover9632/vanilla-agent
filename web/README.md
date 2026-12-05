# web/ — the chat frontend

Next.js (App Router) + TypeScript + Tailwind, per ADR-013. The specification lives in
[`docs/plan.md`](../docs/plan.md) (§7 the HTTP/SSE contract this talks to, §10 the quality
gates, §11 the run shape); progress per TODO lives in
[`docs/progress.md`](../docs/progress.md). This file is only "what is in this directory and
how do I run it".

## Run

```bash
make web-install          # npm ci (once per checkout / after a lockfile change)
make dev                  # API on :8000 + this on :3000
make dev FAKE_PROVIDER=1  # …with the scripted provider: nothing is spent, no network used
```

Open `http://127.0.0.1:3000`. Accounts come from `POST /auth/register` (open registration,
§8.11) — the register _page_ is T5.5, so until then create one through the API.

## Why the API is same-origin

`next.config.ts` rewrites `/api/v1/*` to the service. The browser therefore never names the
service's port, which is what makes the session cookie work: it is `SameSite=Lax` (§8.1), so
a cross-origin `fetch` from `:3000` to `:8000` would arrive unauthenticated and every route
would answer 401 — and the wrong fix for that symptom is CORS plus `SameSite=None`, which
would widen the CSRF surface (§8.3) to serve a convenience of local development. At deploy
time a reverse proxy takes over this job (T13.6); nothing here changes.

Override the target with `VANILLA_API_ORIGIN` when the service does not listen on
`127.0.0.1:8000`.

## Layout

| Path                                                                       | What it owns                                                                                                                                                                                                                                                                                                                                                                                                             |
| -------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `src/types/generated/api.ts`                                               | **Generated. Do not edit.** Every wire shape, from the service's pydantic models (`make gen-ts`; `make lint` fails on drift — T5.3).                                                                                                                                                                                                                                                                                     |
| `src/lib/api.ts`                                                           | Transport only: the `/api/v1` surface, the CSRF double-submit, §7's error envelope → one typed `ApiFailure`.                                                                                                                                                                                                                                                                                                             |
| `src/lib/sse.ts`                                                           | The stream: a spec-compliant frame parser and a reconnecting reader over `fetch` + `ReadableStream` (no `EventSource` — ADR-013).                                                                                                                                                                                                                                                                                        |
| `src/lib/reduce.ts`                                                        | Events → UI state. Pure fold: dedupe on `(run_id, seq)`, and the rule that a terminal frame with no paired `message.completed` closes its bubble as aborted (§4, landed here by T4.5/T5.1).                                                                                                                                                                                                                              |
| `src/lib/useSession.ts`, `useChat.ts`, `useInterrupts.ts`, `useThreads.ts` | The hooks the pages compose: "who is signed in", "this thread's transcript", "what is waiting for an answer", "the thread list". One per consumer by design — the cross-tree need is met by an invalidation event on `window` (`THREADS_CHANGED_EVENT`, `INTERRUPTS_CHANGED_EVENT`), not by a shared provider.                                                                                                           |
| `src/lib/interrupts.ts`                                                    | The approval UI's pure layer (T8.5): a row's `interrupt.type` picks the reader and every field is narrowed one at a time, so §13-D6 is structural — there is no key on a card that could hold a `rule_source`, a file name or a YAML fragment. Also the queue's state machine (a page replaces rather than unions, in-flight, 409/404/400/401 classification, dismissal, expiry) and the single author of its sentences. |
| `src/components/ApprovalCard.tsx`                                          | The tray docked above the composer: one card per pending wait, three renderings (`permission` / `question` / `plan_approval`) over one `POST /resolve`. **Not** a modal — a parked run needs the conversation readable while it waits, so it is a live region (`role="group"`), not a dialog. ✕ hides without answering.                                                                                                 |
| `src/components/MessageRow.tsx`                                            | One row shape for both sources (history row / live bubble), so the answer does not look different depending on whether it was watched.                                                                                                                                                                                                                                                                                   |
| `src/app/{page,login,chat}`                                                | `/` signpost, `/login`, `/chat`. Thread list, markdown and capabilities sidebar are T5.5.                                                                                                                                                                                                                                                                                                                                |
| `src/lib/testing.ts`                                                       | Test-only wire builders (not imported by any page).                                                                                                                                                                                                                                                                                                                                                                      |

## Gates

```bash
make web-lint    # eslint + tsc --noEmit + prettier --check
make web-test    # vitest: the decoder, the reducer, the transport
make web-build   # next build
make web-check   # all three
```

They are deliberately **not** wired into `make lint`: that gate's consumers (editor, CI's
Python stage) should not turn red because nobody ran `npm ci` here. Whether to merge them is
an M13 decision (docs/plan.md §10).
