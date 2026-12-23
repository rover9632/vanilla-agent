"use client";

/** The workspace browse page (M17 §7, T17.7 foundation + T17.8 tree).

A **top-level route sibling of `/chat`**, not a chat sub-panel: the workspace
is one per-user directory shared across every thread (the identity key is the
user id, not a thread), so it does not belong under a thread-scoped layout. It
gets its own minimal chrome (no shared sidebar — the user chose a file-manager
feel), with `<Link>`s both directions (Chat here, Workspace in the chat
sidebar).

`useSearchParams` lives in the inner component under a `Suspense` boundary —
Next's static shell cannot be generated while the search-param read is
unbounded, and the fallback here is the same one-frame loading state the
session gate already paints. The selected file is the whole URL state
(`?path=`): shareable, back-button-correct, and every row is a `<Link>`
(the navigation doctrine `Sidebar` records — no imperative push anywhere).

The gate mirrors `/chat`: an anonymous visitor is redirected to `/login` (a
file browser with no session is a lie), and `unreachable` gets the same honest
service-down screen the root signpost shows — no empty tree dressed up as
"you have no files" when the truth is "the service did not answer".
*/

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";

import { ResetWorkspaceDialog } from "@/components/ResetWorkspaceDialog";
import { WorkspaceFileTree } from "@/components/WorkspaceFileTree";
import { WorkspacePreviewPane } from "@/components/WorkspacePreviewPane";
import { WorkspaceStatusBar } from "@/components/WorkspaceStatusBar";
import { resetWorkspace } from "@/lib/api";
import { describe } from "@/lib/describe";
import { useSession } from "@/lib/useSession";
import { useWorkspacePreview } from "@/lib/useWorkspacePreview";
import { useWorkspaceState } from "@/lib/useWorkspaceState";
import { useWorkspaceTree } from "@/lib/useWorkspaceTree";
import { nextResetPhase } from "@/lib/wstree";
import type { ResetEvent, ResetPhase } from "@/lib/wstree";
import type { WorkspaceResetView } from "@/types/generated/api";

export default function WorkspacePage() {
  return (
    <Suspense
      fallback={
        <main className="flex min-h-screen items-center justify-center">
          <p className="text-sm text-stone-500">loading…</p>
        </main>
      }
    >
      <WorkspaceInner />
    </Suspense>
  );
}

function WorkspaceInner() {
  const { state, user, signOut } = useSession();
  const router = useRouter();
  const authed = state === "authenticated";
  const status = useWorkspaceState(authed);
  const searchParams = useSearchParams();
  const selected = authed ? searchParams.get("path") : null;
  const tree = useWorkspaceTree(authed, selected);
  const preview = useWorkspacePreview(selected);

  // Reset flow (T17.10): the phase machine is pure in wstree (tested);
  // this component only dispatches events and owns the one POST — fired
  // from the confirm button, never from an effect, so the double-send
  // guard is the machine's job and the DOM's, not a flag's.
  const [resetPhase, setResetPhase] = useState<ResetPhase>("idle");
  const [resetResult, setResetResult] = useState<WorkspaceResetView | null>(
    null,
  );
  const [resetError, setResetError] = useState<string | null>(null);
  const resetEvent = useCallback((event: ResetEvent) => {
    setResetPhase((phase) => nextResetPhase(phase, event));
  }, []);
  const confirmReset = useCallback(() => {
    resetEvent("confirm"); // confirming → sending
    resetWorkspace().then(
      (view) => {
        setResetResult(view);
        setResetError(null);
        resetEvent("ok");
        // Full refresh behind the result card: the tree and the sandbox chip
        // both went stale under the wipe/stop.
        status.retry();
        tree.refresh();
      },
      (cause) => {
        setResetError(describe(cause));
        resetEvent("fail");
      },
    );
  }, [resetEvent, status, tree]);

  // A redirect (not a thread navigation): same shape as the root signpost and
  // the sidebar sign-out, which also use `router.replace`. The `router.push`
  // hazard T5.5 recorded is specific to switching threads during a terminal-
  // frame burst; there is no stream here and no state to race.
  useEffect(() => {
    if (state === "anonymous") router.replace("/login");
  }, [state, router]);

  if (state === "unreachable") {
    return (
      <main className="mx-auto flex min-h-screen max-w-md flex-col justify-center gap-2 px-6">
        <h1 className="text-lg font-semibold">Cannot reach the service</h1>
        <p className="text-sm text-stone-600">
          workspace files need the agent service, and it did not answer
        </p>
        <Link href="/" className="text-xs text-sky-700 hover:underline">
          ← back
        </Link>
      </main>
    );
  }

  if (!authed) {
    return (
      <main className="flex min-h-screen items-center justify-center">
        <p className="text-sm text-stone-500">loading…</p>
      </main>
    );
  }

  const refresh = () => {
    status.retry();
    tree.refresh();
  };

  return (
    <div className="flex h-screen w-full flex-col">
      <header className="flex items-center justify-between gap-3 border-b border-stone-200 bg-stone-100 px-4 py-2.5">
        <span className="text-sm font-semibold">
          <Link href="/chat" className="text-stone-400 hover:text-stone-600">
            ← Chat
          </Link>
          <span className="mx-2 text-stone-300">/</span>
          Workspace
        </span>
        <div className="flex items-center gap-3 text-xs">
          <button
            type="button"
            onClick={refresh}
            className="rounded border border-stone-300 px-2 py-0.5 text-stone-600 hover:bg-stone-200"
          >
            refresh
          </button>
          <button
            type="button"
            onClick={() => {
              setResetError(null);
              setResetResult(null);
              resetEvent("ask");
            }}
            className="rounded border border-red-200 px-2 py-0.5 text-red-600 hover:bg-red-50"
          >
            reset…
          </button>
          <span className="truncate text-stone-500" title={user?.email ?? ""}>
            {user?.email ?? ""}
          </span>
          <button
            type="button"
            className="text-stone-600 hover:underline"
            onClick={() =>
              void signOut()
                .then(() => router.replace("/login"))
                .catch(() => {
                  // Failed sign-out: stay put rather than pretend (the sidebar
                  // records the same rule — the server session may still be live).
                })
            }
          >
            sign out
          </button>
        </div>
      </header>

      <div className="border-b border-stone-200 px-4 py-2">
        <WorkspaceStatusBar
          status={status.status}
          error={status.error}
          data={status.data}
          onRetry={status.retry}
        />
      </div>

      {/* Two-column body (md+): tree | preview. Below `md` the two share one
          column and the URL decides which shows: no selection → the tree,
          a selection → the preview with a ← files link that clears `path`.
          The preview pane fills in T17.9. */}
      {/* 30rem: long agent-generated file names must be readable without
          hover; below md the column is full-width anyway. */}
      <div className="grid min-h-0 flex-1 grid-cols-1 md:grid-cols-[30rem_1fr]">
        <section
          aria-label="files"
          className={`min-h-0 overflow-y-auto border-r border-stone-200 p-2 ${
            selected ? "hidden md:block" : "block"
          }`}
        >
          <WorkspaceFileTree
            dirs={tree.dirs}
            expanded={tree.expanded}
            selectedPath={selected}
            onToggle={tree.toggle}
            onLoadMore={tree.loadMore}
            onRetry={tree.retry}
          />
        </section>
        <section
          aria-label="preview"
          className={`min-h-0 overflow-y-auto p-4 ${
            selected ? "block" : "hidden md:block"
          }`}
        >
          {selected ? (
            <>
              <Link
                href="/workspace"
                className="mb-3 inline-block text-xs text-sky-700 hover:underline md:hidden"
              >
                ← files
              </Link>
              <WorkspacePreviewPane path={selected} view={preview} />
            </>
          ) : (
            <p className="text-xs text-stone-400">select a file to preview</p>
          )}
        </section>
      </div>

      <ResetWorkspaceDialog
        phase={resetPhase}
        result={resetResult}
        error={resetError}
        onAsk={() => resetEvent("ask")}
        onCancel={() => resetEvent("cancel")}
        onConfirm={confirmReset}
        onClose={() => resetEvent("close")}
      />
    </div>
  );
}
