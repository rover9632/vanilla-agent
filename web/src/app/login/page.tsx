"use client";

/**
 * `/login` (§7's `POST /auth/login`, §8.3's CSRF exemption).
 *
 * One detail here is load-bearing rather than cosmetic: the submit does **not** read a
 * CSRF token. A brand-new browser has never been issued one, and the only places that mint
 * it are login/register/me — so demanding it on login is a permanent 403 (§8.3 records
 * exactly that deadlock). `lib/api.ts` mirrors the server's exemption list by sending the
 * header only when a token exists; this page simply never mentions one.
 *
 * The failure copy is deliberately coarse. The service answers a bad credential with a
 * generic 401 and `invalid_request`/`unauthenticated` codes on purpose (T3.1's timing
 * treatment exists so the response cannot grade an attacker's input), so the page repeats
 * the server's message instead of inventing "wrong password" — and for a 429 it says what
 * the user can actually do, which is wait.
 */

import { useState } from "react";
import { useRouter } from "next/navigation";

import { ApiFailure, login } from "@/lib/api";
import { useSession } from "@/lib/useSession";

export default function LoginPage() {
  const router = useRouter();
  const { state, refresh } = useSession();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Already signed in: /login is not a place you should be able to sit on.
  if (state === "authenticated") {
    return <Redirected />;
  }

  async function submit(): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      await login({ email, password });
      // The response set both cookies (session + the freshly minted CSRF value), so the
      // next route's non-safe calls are already armed. `refresh` is not needed for the
      // redirect, but it is what makes `/` see an authenticated session without a second
      // round trip of its own if the user comes back here.
      void refresh();
      router.replace("/chat/new");
    } catch (cause) {
      setError(message(cause));
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto flex min-h-screen w-full max-w-sm flex-col justify-center gap-6 px-6">
      <div>
        <h1 className="text-xl font-semibold">vanilla-agent</h1>
        <p className="mt-1 text-sm text-stone-600">sign in to your workspace</p>
      </div>

      <form
        className="flex flex-col gap-4"
        onSubmit={(event) => {
          event.preventDefault();
          void submit();
        }}
      >
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-stone-700">Email</span>
          <input
            type="email"
            autoComplete="username"
            required
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            className="rounded-md border border-stone-300 bg-white px-3 py-2 text-sm outline-none focus:border-stone-500"
          />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-stone-700">Password</span>
          <input
            type="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            className="rounded-md border border-stone-300 bg-white px-3 py-2 text-sm outline-none focus:border-stone-500"
          />
        </label>

        <button
          type="submit"
          disabled={busy}
          className="rounded-md bg-stone-900 px-3 py-2 text-sm font-medium text-white disabled:opacity-50"
        >
          {busy ? "signing in…" : "sign in"}
        </button>
      </form>

      {error !== null ? (
        <p role="alert" className="text-sm text-red-700">
          {error}
        </p>
      ) : null}

      <p className="text-xs text-stone-500">
        No account yet?{" "}
        <a href="/register" className="text-sky-700 hover:underline">
          register
        </a>{" "}
        — or ask the operator to create one.
      </p>
    </main>
  );
}

/** Kept as a component rather than a `useEffect` redirect so the render pass that detects
 *  an existing session cannot paint a login form for one frame. */
function Redirected() {
  return (
    <main className="flex min-h-screen items-center justify-center">
      <p className="text-sm text-stone-500">already signed in…</p>
    </main>
  );
}

function message(cause: unknown): string {
  if (cause instanceof ApiFailure) {
    if (cause.code === "network_error") return "cannot reach the service";
    if (cause.status === 401) return "email or password is not right";
    if (cause.status === 429) {
      return "too many attempts — try again in a little while";
    }
    if (cause.status === 403)
      return "the form was rejected; reload and try again";
    return cause.message;
  }
  return cause instanceof Error ? cause.message : "sign-in failed";
}
