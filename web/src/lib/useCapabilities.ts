"use client";

/**
 * `GET /capabilities` for the sidebar (T5.5).
 *
 * One fetch per mount, by design: §7's capability view belongs to the live config
 * snapshot (SIGHUP rotates it server-side), and there is no push channel for "the
 * snapshot changed" — so the panel says *what this mount saw* and the retry button is
 * the staleness escape hatch. A poll here would be the frontend inventing a server
 * event that does not exist.
 *
 * The result is **stamped with its attempt** rather than overwritten: a response that
 * lands after a retry carries the old stamp and is never the live one, so staleness is
 * decided at read time with no effect-time state writes (the react-hooks lint and the
 * race have the same fix here). It also means this hook needs no `ignore` flag — the
 * stamp is the ignore flag, made visible.
 *
 * This hook only *reads*. What the sidebar must never do is reconstruct what the
 * service deliberately omits (§7: source hashes, MCP command lines, hook matchers are
 * shell-surface facts) — `CapabilitiesPanel` renders named fields of the typed response
 * and nothing else, and `capabilities.test.tsx` pins that a shape the server did not
 * send cannot appear through this layer either.
 */

import { useCallback, useEffect, useState } from "react";

import { describe } from "@/lib/describe";
import { getCapabilities } from "@/lib/api";
import type { CapabilitiesResponse } from "@/types/generated/api";

export type CapabilitiesStatus = "loading" | "ready" | "failed";

export interface CapabilitiesView {
  data: CapabilitiesResponse | null;
  status: CapabilitiesStatus;
  error: string | null;
  retry: () => void;
}

interface Stamped<T> {
  attempt: number;
  value: T;
}

export function useCapabilities(enabled: boolean): CapabilitiesView {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<Stamped<CapabilitiesResponse> | null>(
    null,
  );
  const [failure, setFailure] = useState<Stamped<string> | null>(null);

  useEffect(() => {
    if (!enabled) return;
    const mine = attempt;
    getCapabilities().then(
      (response) => setResult({ attempt: mine, value: response }),
      (cause) => setFailure({ attempt: mine, value: describe(cause) }),
    );
  }, [enabled, attempt]);

  const live = result !== null && result.attempt === attempt ? result : null;
  const failed =
    failure !== null && failure.attempt === attempt ? failure : null;

  const retry = useCallback(() => setAttempt((n) => n + 1), []);

  return {
    data: live?.value ?? null,
    status: live ? "ready" : failed ? "failed" : "loading",
    error: failed?.value ?? null,
    retry,
  };
}
