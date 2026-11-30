"use client";

/**
 * `/register` (§7's open `POST /auth/register`, §8.11's per-IP buckets, T5.5).
 *
 * The shape is the login page's, with the one server-contract difference that matters:
 * **register does not sign you in** (201 and deliberately no session cookie — T3.3's
 * acceptance is "you can log in next", not "you are in"). So success is a stated
 * outcome with a button toward `/login`, never an auto-redirect: the user must still
 * type the password once, and a silent bounce to `/chat` would be the lie — the
 * credentials in the jar are none.
 *
 * Like login, this call needs no CSRF token (§8.3's exemption, and the same first-visit
 * deadlock argument: the minting happens *in* the response). `lib/api.ts` sends the
 * header only when a cookie exists, so this page never mentions one.
 *
 * The copy per status (§7 + `registration.py`): 400 carries the server's own policy
 * sentence (email shape / password rules — worth showing verbatim, it is the form's
 * spec); 409 "an account already exists" is a *login* prompt, not a dead end; 429 is
 * the registration bucket (per-IP hour + day, distinct from login's buckets), and 403
 * means `registration.open=false` on this deployment — which the service does not
 * advertise anywhere a visitor can read before trying, so this page is the probe.
 */

import { useState } from "react";
import { useRouter } from "next/navigation";

import { register } from "@/lib/api";
import { registerFailureCopy } from "@/lib/authcopy";
import { useSession } from "@/lib/useSession";

export default function RegisterPage() {
  const router = useRouter();
  const { state } = useSession();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [mismatch, setMismatch] = useState(false);
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);

  // Already signed in: like /login, not a place to sit on.
  if (state === "authenticated") {
    return (
      <main className="flex min-h-screen items-center justify-center">
        <p className="text-sm text-stone-500">already signed in…</p>
      </main>
    );
  }

  async function submit(): Promise<void> {
    setError(null);
    // Client-side confirm: the server sees `password` only (RegisterBody has one field),
    // so a mismatch is purely this form's business and must not cost a round trip.
    if (password !== confirm) {
      setMismatch(true);
      return;
    }
    setMismatch(false);
    setBusy(true);
    try {
      await register({ email, password });
      setDone(true);
    } catch (cause) {
      setError(registerFailureCopy(cause));
    } finally {
      setBusy(false);
    }
  }

  if (done) {
    return (
      <main className="mx-auto flex min-h-screen w-full max-w-sm flex-col justify-center gap-4 px-6">
        <h1 className="text-xl font-semibold">account created</h1>
        <p className="text-sm text-stone-600">
          Registration does not sign you in — use the same email and password
          now.
        </p>
        <button
          type="button"
          onClick={() => router.replace("/login")}
          className="rounded-md bg-stone-900 px-3 py-2 text-sm font-medium text-white"
        >
          go to sign in
        </button>
      </main>
    );
  }

  return (
    <main className="mx-auto flex min-h-screen w-full max-w-sm flex-col justify-center gap-6 px-6">
      <div>
        <h1 className="text-xl font-semibold">vanilla-agent</h1>
        <p className="mt-1 text-sm text-stone-600">create an account</p>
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
            autoComplete="new-password"
            required
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            className="rounded-md border border-stone-300 bg-white px-3 py-2 text-sm outline-none focus:border-stone-500"
          />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-stone-700">Repeat password</span>
          <input
            type="password"
            autoComplete="new-password"
            required
            value={confirm}
            onChange={(event) => setConfirm(event.target.value)}
            className="rounded-md border border-stone-300 bg-white px-3 py-2 text-sm outline-none focus:border-stone-500"
          />
          {mismatch ? (
            <span className="text-xs text-red-700">
              the two passwords do not match
            </span>
          ) : null}
        </label>

        <button
          type="submit"
          disabled={busy}
          className="rounded-md bg-stone-900 px-3 py-2 text-sm font-medium text-white disabled:opacity-50"
        >
          {busy ? "creating account…" : "create account"}
        </button>
      </form>

      {error !== null ? (
        <p role="alert" className="text-sm text-red-700">
          {error}
        </p>
      ) : null}

      <p className="text-xs text-stone-500">
        <a href="/login" className="text-sky-700 hover:underline">
          sign in
        </a>{" "}
        instead — accounts may also be created by the operator.
      </p>
    </main>
  );
}
