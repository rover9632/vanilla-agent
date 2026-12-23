"use client";

/** The reset confirmation dialog (M17/T17.10).

Presentational: the phase machine lives in `wstree.ts` (`nextResetPhase`,
tested there), the API call and refresh live in the page; this component
only renders the phase and fires callbacks. Three promises it exists to
keep:

- **the destructive verb names itself.** The confirming card spells out
  exactly what dies (root files + the user's container) and exactly what
  survives (`attachments/` — the server's `kept` list, not our copy), so
  consent is to a fact list, not to the word "reset".
- **single send.** `sending` disables every control (scrim click included);
  a second click cannot ride a POST in flight — the machine refuses the
  transition and the DOM refuses the click.
- **the result is the server's answer, not a guess.** The done card quotes
  `removed_entries`/`container` verbatim; a failure names the error and
  offers try-again without re-litigating the confirmation.
*/

import type { ResetPhase } from "@/lib/wstree";
import type { WorkspaceResetView } from "@/types/generated/api";

export interface ResetWorkspaceDialogProps {
  phase: ResetPhase;
  result: WorkspaceResetView | null;
  error: string | null;
  onAsk: () => void;
  onCancel: () => void;
  onConfirm: () => void;
  onClose: () => void;
}

export function ResetWorkspaceDialog({
  phase,
  result,
  error,
  onAsk,
  onCancel,
  onConfirm,
  onClose,
}: ResetWorkspaceDialogProps) {
  if (phase === "idle") return null;

  const sending = phase === "sending";
  const card = (
    <div className="w-full max-w-md rounded-lg border border-stone-200 bg-white p-5 shadow-lg">
      {phase === "confirming" || sending ? (
        <>
          <h2 className="text-sm font-semibold text-stone-800">
            Reset this workspace?
          </h2>
          <ul className="mt-3 space-y-1.5 text-[13px] text-stone-600">
            <li>
              Deletes <strong>all files</strong> in your workspace root —
              nothing deleted here can be recovered.
            </li>
            <li>
              Stops your sandbox container (in-flight work inside it ends; a
              running conversation may create new files afterwards).
            </li>
            <li>
              Keeps <strong>attachments/</strong> — uploaded attachments and the
              files your message history points at stay intact.
            </li>
          </ul>
          <div className="mt-4 flex justify-end gap-2">
            <button
              type="button"
              disabled={sending}
              onClick={onCancel}
              className="rounded border border-stone-300 px-3 py-1.5 text-xs text-stone-600 hover:bg-stone-100 disabled:opacity-50"
            >
              cancel
            </button>
            <button
              type="button"
              disabled={sending}
              onClick={onConfirm}
              className="rounded bg-red-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-red-500 disabled:opacity-50"
            >
              {sending ? "resetting…" : "delete files & stop container"}
            </button>
          </div>
        </>
      ) : null}

      {phase === "done" && result ? (
        <>
          <h2 className="text-sm font-semibold text-stone-800">
            Workspace reset
          </h2>
          <p className="mt-3 text-[13px] text-stone-600">
            Removed <strong>{result.removed_entries}</strong>{" "}
            {result.removed_entries === 1 ? "entry" : "entries"}; container:{" "}
            <strong>{result.container}</strong>. Kept:{" "}
            <span className="font-mono text-[12px]">
              {result.kept.join(", ") || "(nothing)"}
            </span>
            .
          </p>
          <div className="mt-4 flex justify-end">
            <button
              type="button"
              onClick={onClose}
              className="rounded bg-stone-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-stone-700"
            >
              done
            </button>
          </div>
        </>
      ) : null}

      {phase === "failed" ? (
        <>
          <h2 className="text-sm font-semibold text-red-700">Reset failed</h2>
          <p className="mt-3 text-[13px] text-stone-600">
            {error ?? "the request did not complete"}
          </p>
          <div className="mt-4 flex justify-end gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded border border-stone-300 px-3 py-1.5 text-xs text-stone-600 hover:bg-stone-100"
            >
              close
            </button>
            <button
              type="button"
              onClick={onAsk}
              className="rounded bg-red-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-red-500"
            >
              try again
            </button>
          </div>
        </>
      ) : null}
    </div>
  );

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-stone-900/30 p-4"
      role="dialog"
      aria-modal="true"
      aria-label="reset workspace"
      onClick={sending ? undefined : onClose}
    >
      {/* stop propagation so clicks inside the card don't close it */}
      <div onClick={(e) => e.stopPropagation()}>{card}</div>
    </div>
  );
}
