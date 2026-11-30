"use client";

/**
 * `/` is a signpost, not a screen: authenticated → `/chat`, otherwise → `/login`.
 *
 * It is the route that proves §8.3's issuance story end-to-end — a cold browser has no
 * CSRF cookie, the first thing it does is `GET /auth/me`, that call sets the double-submit
 * cookie, and every later non-safe request echoes it. A server-side redirect could not do
 * that: the session gate lives in the service, and the only party that knows whether *this
 * browser* has a session is the browser itself after it has been told 401.
 *
 * The three non-redirect states are the three ways this page can legitimately be looked at:
 * `checking` is a flash, `unreachable` is the service being down (a login form would be a
 * lie — there is nothing to post to), and `anonymous` sends you to /login.
 */

import { useEffect } from "react";
import { useRouter } from "next/navigation";

import { useSession } from "@/lib/useSession";

export default function RootPage() {
  const { state, error } = useSession();
  const router = useRouter();

  useEffect(() => {
    if (state === "authenticated") router.replace("/chat/new");
    if (state === "anonymous") router.replace("/login");
  }, [state, router]);

  if (state === "unreachable") {
    return (
      <main className="mx-auto flex min-h-screen max-w-md flex-col justify-center gap-2 px-6">
        <h1 className="text-lg font-semibold">Cannot reach the service</h1>
        <p className="text-sm text-stone-600">
          {error?.message ?? "the agent service did not answer"}
        </p>
        {error?.requestId ? (
          <p className="font-mono text-xs text-stone-400">
            request {error.requestId}
          </p>
        ) : null}
      </main>
    );
  }

  return (
    <main className="flex min-h-screen items-center justify-center">
      <p className="text-sm text-stone-500">loading…</p>
    </main>
  );
}
