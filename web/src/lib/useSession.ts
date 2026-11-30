"use client";

/**
 * Who is logged in, asked the only way it can be asked: `GET /auth/me` (§7).
 *
 * Three states rather than two, because the failure modes are different people. A 401 is
 * "you are not signed in" and sends the visitor to /login; a `network_error` is "the
 * service is unreachable" and must *not* — rewriting to the login page there produces a
 * login form that cannot work, which reads to the user as a wrong password they did not
 * type. The third case, a 401 after having been authenticated, is the session expiring or
 * a password change revoking it (§8.1's `sessions_revoked`), and looks identical to the
 * first from here.
 *
 * There is no token in this file. The session bearer is an HttpOnly cookie the browser
 * attaches, and the CSRF value is read from its cookie at request time by `lib/api.ts`;
 * neither is ever put in state, `localStorage`, or a URL. That is not a style preference:
 * §8.1 chose opaque-token-lookup sessions precisely so there is no payload for the page to
 * hold, and a frontend that copied the cookie somewhere would undo the HttpOnly half of it.
 */

import { useCallback, useEffect, useState } from "react";

import { ApiFailure, getMe, logout } from "@/lib/api";
import type { AuthUser, MeResponse } from "@/types/generated/api";

/** The probe's verdict, decided outside React so the effect's only job is to write it.
 *  `anonymous` and `unreachable` are separated here — at the HTTP layer they are one
 *  `catch` apart, and the distinction is exactly what a caller must not lose. */
type Verdict =
  | { kind: "authenticated"; user: AuthUser }
  | { kind: "anonymous" }
  | { kind: "unreachable"; failure: ApiFailure | null };

async function probe(): Promise<Verdict> {
  try {
    const me: MeResponse = await getMe();
    return { kind: "authenticated", user: me.user };
  } catch (cause) {
    const failure = cause instanceof ApiFailure ? cause : null;
    if (failure?.unauthenticated === true) return { kind: "anonymous" };
    return { kind: "unreachable", failure };
  }
}

export type SessionState =
  "checking" | "anonymous" | "unreachable" | "authenticated";

export interface SessionView {
  state: SessionState;
  user: AuthUser | null;
  /** Set when `/auth/me` failed with something that is not "no session". */
  error: ApiFailure | null;
  refresh: () => Promise<void>;
  signOut: () => Promise<void>;
}

export function useSession(): SessionView {
  const [state, setState] = useState<SessionState>("checking");
  const [user, setUser] = useState<AuthUser | null>(null);
  const [error, setError] = useState<ApiFailure | null>(null);

  const write = useCallback((verdict: Verdict): void => {
    if (verdict.kind === "authenticated") {
      setUser(verdict.user);
      setError(null);
      setState("authenticated");
      return;
    }
    setUser(null);
    if (verdict.kind === "anonymous") {
      setError(null);
      setState("anonymous");
      return;
    }
    // A 403 (`permission_denied`) is not a session problem — `/auth/me` is a safe method
    // and needs no CSRF token — so it lands here too, honestly labelled.
    setError(verdict.failure);
    setState("unreachable");
  }, []);

  const refresh = useCallback(async (): Promise<void> => {
    write(await probe());
  }, [write]);

  const signOut = useCallback(async (): Promise<void> => {
    try {
      await logout();
    } catch (cause) {
      // "Already not signed in" is the outcome the caller wanted, so it is not an error.
      // Anything else is: a 500 or an unreachable service means the server-side session is
      // probably still live, and pretending otherwise would sign the user out of the screen
      // while leaving the credential in the jar.
      if (cause instanceof ApiFailure && cause.unauthenticated) {
        setUser(null);
        setState("anonymous");
        return;
      }
      throw cause;
    }
    setUser(null);
    setState("anonymous");
  }, []);

  // The probe is an external-system read (a cookie-bearing HTTP call), so it belongs in an
  // effect — and its result is written from the completion callback rather than
  // synchronously, which is both what the React-Compiler lint is asking for and what avoids
  // setting state on a component that has already unmounted.
  useEffect(() => {
    let ignore = false;
    probe().then((verdict) => {
      if (!ignore) write(verdict);
    });
    return () => {
      ignore = true;
    };
  }, [write]);

  return { state, user, error, refresh, signOut };
}
