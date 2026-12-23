"use client";

/** `GET /workspaces/current` for the /workspace page header (M17/T17.7).

The shape is a deliberate copy of `useCapabilities.ts`: one fetch per mount,
gated on the session, the result stamped with its attempt so a late response
can never overwrite a newer one, and `retry` as the only staleness escape —
there is no "the sandbox changed" push channel (status is read on demand
server-side too, ADR-005's long-lived container), so polling here would be
the frontend inventing a server event that does not exist. The workspace page
carries no live stream of its own; Refresh (header) is the honest verb.
*/

import { useCallback, useEffect, useState } from "react";

import { getWorkspaceState } from "@/lib/api";
import { describe } from "@/lib/describe";
import type { WorkspaceStateView } from "@/types/generated/api";

export type WorkspaceStateStatus = "loading" | "ready" | "failed";

export interface WorkspaceStatusView {
  data: WorkspaceStateView | null;
  status: WorkspaceStateStatus;
  error: string | null;
  retry: () => void;
}

interface Stamped<T> {
  attempt: number;
  value: T;
}

export function useWorkspaceState(enabled: boolean): WorkspaceStatusView {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<Stamped<WorkspaceStateView> | null>(
    null,
  );
  const [failure, setFailure] = useState<Stamped<string> | null>(null);

  useEffect(() => {
    if (!enabled) return;
    const mine = attempt;
    getWorkspaceState().then(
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
