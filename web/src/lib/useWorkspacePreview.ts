"use client";

/** Preview fetch for the selected workspace file (M17/T17.9).

Keyed by path, not by attempt-number-alone like the other hooks: switching
selections is the common event here, and a response for the PREVIOUS path
must never paint the new pane — the result carries its path and is live only
while it matches. The effect's teardown flag is the same guard in the other
direction (unmount = drop silently).

`failureStatus` is exposed because the pane's classification branches on it:
a 413 is not a failure to apologize for, it is the server saying "this file
is over the preview budget" and the honest download card (the refusal-then-
download contract from §7/T17.5).
*/

import { useEffect, useState } from "react";

import { ApiFailure, getWorkspacePreview } from "@/lib/api";
import { describe } from "@/lib/describe";
import type { WorkspacePreview } from "@/types/generated/api";

export type PreviewStatus = "idle" | "loading" | "ready" | "failed";

export interface WorkspacePreviewView {
  data: WorkspacePreview | null;
  /** The failed fetch's HTTP status (413 renders as the too-large card), or
   *  `null` for a network failure with no response. */
  failureStatus: number | null;
  error: string | null;
  status: PreviewStatus;
  retry: () => void;
}

export function useWorkspacePreview(path: string | null): WorkspacePreviewView {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{
    path: string;
    value: WorkspacePreview;
  } | null>(null);
  const [failure, setFailure] = useState<{
    path: string;
    status: number | null;
    message: string;
  } | null>(null);

  useEffect(() => {
    if (path === null || path === "") return;
    let live = true;
    getWorkspacePreview(path).then(
      (value) => {
        if (live) setResult({ path, value });
      },
      (cause) => {
        if (!live) return;
        const status = cause instanceof ApiFailure ? cause.status : null;
        setFailure({ path, status, message: describe(cause) });
      },
    );
    return () => {
      live = false;
    };
  }, [path, attempt]);

  const current = result !== null && result.path === path ? result : null;
  const currentFailure =
    failure !== null && failure.path === path ? failure : null;
  // A newer success outranks an older failure and vice versa is NOT decided
  // here by ordering luck: both stores key on the path they were fetched
  // for, and one path has exactly one live attempt at a time.
  const loading = path !== null && path !== "" && !current && !currentFailure;

  return {
    data: current?.value ?? null,
    failureStatus: currentFailure?.status ?? null,
    error: currentFailure?.message ?? null,
    status:
      path === null || path === ""
        ? "idle"
        : current
          ? "ready"
          : currentFailure
            ? "failed"
            : loading
              ? "loading"
              : "idle",
    retry: () => setAttempt((n) => n + 1),
  };
}
