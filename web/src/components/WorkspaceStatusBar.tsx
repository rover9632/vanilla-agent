"use client";

/** The /workspace header status strip (M17/T17.7).

Presentational and field-named, like `CapabilitiesPanel`: props are the typed
`WorkspaceStateView` plus the fetch status, and it renders those named fields
and nothing else — a future server field cannot leak to the DOM through a
spread. The chip color is the one interpretation it adds (via the pure
`sandboxTone` in `wstree`); everything else is the server's words.

The strip answers the two questions a file manager header must: *is my
sandbox live* (the container chip, plus the TTL/image the server chose to
expose) and *does this deployment even have one* (`disabled`/`unknown` render
in amber with a sentence that says the view degraded, not that the files are
gone — those stay readable regardless, ADR-006). `root_exists=false` is a
first-run hint, not an error.
*/

import { sandboxTone } from "@/lib/wstree";
import type { WorkspaceStateStatus } from "@/lib/useWorkspaceState";
import type { WorkspaceStateView } from "@/types/generated/api";

export interface WorkspaceStatusBarProps {
  status: WorkspaceStateStatus;
  error: string | null;
  data: WorkspaceStateView | null;
  onRetry: () => void;
}

const TONE_CLASS: Record<"sky" | "stone" | "amber", string> = {
  sky: "bg-sky-100 text-sky-800 border-sky-200",
  stone: "bg-stone-100 text-stone-600 border-stone-200",
  amber: "bg-amber-50 text-amber-700 border-amber-200",
};

export function WorkspaceStatusBar({
  status,
  error,
  data,
  onRetry,
}: WorkspaceStatusBarProps) {
  if (status === "loading") {
    return (
      <p className="text-xs text-stone-400" aria-busy>
        checking sandbox…
      </p>
    );
  }
  if (status === "failed") {
    return (
      <div className="flex items-center gap-2 text-xs">
        <span className="rounded-full border border-red-200 bg-red-50 px-2 py-0.5 text-red-700">
          status unavailable
        </span>
        <span className="text-stone-500">{error}</span>
        <button
          type="button"
          onClick={onRetry}
          className="rounded border border-stone-300 px-1.5 py-0.5 text-stone-600 hover:bg-stone-100"
        >
          retry
        </button>
      </div>
    );
  }
  if (data === null) return null;

  const tone = sandboxTone(data.sandbox);
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
      <span
        className={`rounded-full border px-2 py-0.5 font-medium ${TONE_CLASS[tone]}`}
      >
        sandbox: {data.sandbox}
      </span>
      {data.root_exists ? null : (
        <span className="text-stone-400">workspace is empty</span>
      )}
      {data.container_ref ? (
        <span className="font-mono text-stone-400" title="container">
          {data.container_ref}
        </span>
      ) : null}
      <span className="text-stone-400">net: {data.network_mode}</span>
      <span className="text-stone-400">
        idle: {Math.round(data.idle_ttl_s)}s
      </span>
      {data.sandbox === "disabled" || data.sandbox === "unknown" ? (
        // The degraded-but-honest note: files below still read; only the
        // container view is unavailable on this deployment.
        <span className="text-amber-700">
          {data.sandbox === "disabled"
            ? "no sandbox on this deployment"
            : "sandbox status unavailable — files below are unaffected"}
        </span>
      ) : null}
      {/* No standalone refresh here in the ready state: the header's
          `refresh` is its superset (status + tree), and a second button
          doing less is noise. `onRetry` shows exactly where the house
          style puts it — on the failed strip above. */}
    </div>
  );
}
