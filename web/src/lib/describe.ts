/**
 * Turning a failure into one honest sentence, in one place.
 *
 * Moved out of `useChat` when T5.5 gave the sidebar and the capabilities panel the same
 * problem: every caller that catches an `ApiFailure` needs the same three client-side
 * labels translated (`network_error` / `malformed_response` deserve sentences, not the
 * string `"network_error"`), and a UI that invents its own copy per call site is how one
 * outage ends up described four ways.
 */

import { ApiFailure } from "@/lib/api";

export function describe(cause: unknown): string {
  if (cause instanceof ApiFailure) {
    if (cause.code === "network_error") return "cannot reach the service";
    if (cause.code === "malformed_response")
      return "the service returned an unexpected body";
    return cause.message;
  }
  return cause instanceof Error ? cause.message : "unknown error";
}
