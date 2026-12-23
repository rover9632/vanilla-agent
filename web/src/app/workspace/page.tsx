"use client";

/** The workspace browse page (M17 §7, T17.7 foundation).

A **top-level route sibling of `/chat`**, not a chat sub-panel: the workspace
is one per-user directory shared across every thread (the identity key is the
user id, not a thread), so it does not belong under a thread-scoped layout. It
gets its own minimal chrome (no shared sidebar — the user chose a file-manager
feel), with `<Link>`s both directions (Chat here, Workspace in the chat
sidebar).

This slice (T17.7) is the **frame**: session gate, header, status bar, and the
two-column grid the tree (T17.8) and preview (T17.9) panes fill. The reset
button opens the confirmation dialog in T17.10. Nothing here reconstructs a
server fact — every rendered field is from the typed `WorkspaceStateView`, and
the tree/preview hold only what `listWorkspaceFiles`/`getWorkspacePreview`
returned.

The gate mirrors `/chat`: an anonymous visitor is redirected to `/login` (a
file browser with no session is a lie), and `unreachable` gets the same honest
service-down screen the root signpost shows — no empty tree dressed up as
"you have no files" when the truth is "the service did not answer".
*/

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect } from "react";

import { WorkspaceStatusBar } from "@/components/WorkspaceStatusBar";
import { useSession } from "@/lib/useSession";
import { useWorkspaceState } from "@/lib/useWorkspaceState";

export default function WorkspacePage() {
  const { state, user, signOut } = useSession();
  const router = useRouter();
  const authed = state === "authenticated";
  const status = useWorkspaceState(authed);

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

      {/* Two-column body: the file tree (T17.8) fills the left, the preview
          pane (T17.9) the right. Below `md` they stack and the selection
          switches which is shown (T17.8). Left empty here until those land. */}
      <div className="grid min-h-0 flex-1 grid-cols-1 md:grid-cols-[18rem_1fr]">
        <section
          aria-label="files"
          className="min-h-0 overflow-y-auto border-r border-stone-200 p-2 text-xs text-stone-400"
        >
          file list loads here (T17.8)
        </section>
        <section
          aria-label="preview"
          className="min-h-0 overflow-y-auto p-4 text-xs text-stone-400"
        >
          select a file to preview (T17.9)
        </section>
      </div>
    </div>
  );
}
