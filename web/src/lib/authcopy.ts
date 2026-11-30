/**
 * Register-page failure copy (T5.5).
 *
 * Extracted from the page for the same reason `describe` is: the mapping from §7's
 * status/code pairs to sentences is the testable part, and a page component that
 * renders it inline drags `next/navigation` into every case.
 *
 * `app/auth/registration.py`'s failure menu, mirrored here: 400 `invalid_request`
 * (email shape / password policy — the server's message is the useful one), 403
 * `permission_denied` (`registration.open=false`), 409 `conflict` (account exists —
 * the user's next step is *login*, so the sentence says so), 429 `rate_limited`
 * (per-IP hour+day buckets, §8.11/T3.4). Login's coarse copy (`login/page.tsx`'s
 * `message`) is deliberately not reused: registration *should* distinguish "you
 * already have an account" from a typo'd email — leaking that distinction is a
 * product choice the register page makes, where login's enumeration defence does
 * not apply (the account-exists answer is already 409 on `/auth/register` by design,
 * T3.3's open-registration contract).
 */

import { ApiFailure } from "@/lib/api";

export function registerFailureCopy(cause: unknown): string {
  if (cause instanceof ApiFailure) {
    if (cause.code === "network_error") return "cannot reach the service";
    if (cause.code === "malformed_response")
      return "the service returned an unexpected body";
    if (cause.status === 409)
      return "an account already exists for this email — sign in instead";
    if (cause.status === 429)
      return "too many sign-ups from this network — try again later";
    if (cause.status === 403)
      return "registration is closed on this deployment";
    if (cause.status === 400 && cause.fromEnvelope) return cause.message;
    return cause.message;
  }
  return cause instanceof Error ? cause.message : "registration failed";
}
