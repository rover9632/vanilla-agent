"use client";

/** Lazy directory tree state for the /workspace page (M17/T17.8).

Orchestration only — the interesting decisions (folding a page into a
directory's state, which ancestors a deep link must open, the loading/failed
transitions that keep rows visible under a refresh) are pure in
`wstree.ts` and tested there. This hook is where they meet `fetch`: one
in-flight marker per directory with an attempt stamp, so a response that
lands after a retry is never the live one (the same race guard
`useCapabilities` and `useChat` use, per-directory here because the tree
fetches many places at once).

Shape decisions the lint rules made real, not stylistic:
* expansion is **derived** (`mergeExpanded`), not stored-and-synced: a deep
  link opens its ancestors, an explicit user toggle overrides that. No
  effect writes state to "keep up" with the URL — there is nothing to keep
  up with, the URL *is* the input (react-hooks/set-state-in-effect).
* every setState this hook performs runs inside a promise callback, never
  synchronously from an effect body — the loading marker included (one
  microtask late is invisible to a user and honest to the rule).

No polling, no SSE: there is no "the workspace changed" push channel, and
inventing one client-side would be exactly what §7's stream inventory does
not offer. Expand and Refresh are the honest verbs.
*/

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { listWorkspaceFiles } from "@/lib/api";
import { describe } from "@/lib/describe";
import {
  expandAncestors,
  foldPage,
  markFailed,
  markLoading,
  mergeExpanded,
  ROOT_PATH,
  type DirState,
} from "@/lib/wstree";

export interface WorkspaceTreeApi {
  dirs: Record<string, DirState>;
  expanded: Record<string, boolean>;
  /** Collapse/open a directory; first open fetches it. */
  toggle: (dir: string) => void;
  /** Fetch the next page of a directory and append it. */
  loadMore: (dir: string, cursor: string) => void;
  /** Re-run one directory's failed/first load. Does not touch expansion. */
  retry: (dir: string) => void;
  /** Re-fetch the root and every expanded directory (the header Refresh). */
  refresh: () => void;
}

export function useWorkspaceTree(
  enabled: boolean,
  selectedPath: string | null,
): WorkspaceTreeApi {
  const [dirs, setDirs] = useState<Record<string, DirState>>({});
  const [toggled, setToggled] = useState<Record<string, boolean>>({});
  // Per-directory attempt stamps: a late fold must never overwrite a newer
  // attempt, and only a ref survives renders to compare against.
  const attempts = useRef<Record<string, number>>({});

  const load = useCallback(
    (dir: string, mode: "replace" | "append", cursor?: string) => {
      const mine = (attempts.current[dir] ?? 0) + 1;
      attempts.current[dir] = mine;
      const query =
        cursor === undefined ? { path: dir } : { path: dir, cursor };
      void Promise.resolve().then(() => {
        if (attempts.current[dir] !== mine) return;
        if (mode === "replace") {
          setDirs((prev) => markLoading(prev, dir));
        }
        listWorkspaceFiles(query).then(
          (page) => {
            if (attempts.current[dir] === mine) {
              setDirs((prev) => foldPage(prev, dir, page, mode));
            }
          },
          (cause) => {
            if (attempts.current[dir] === mine) {
              setDirs((prev) => markFailed(prev, dir, describe(cause)));
            }
          },
        );
      });
    },
    [],
  );

  // Deep-link seeding: the selection's ancestors and the root are fetched
  // once each (`undefined` = never asked; loading/failed are "asked"). The
  // effect re-runs as `dirs` changes but converges: a loaded dir never
  // re-fetches from here.
  useEffect(() => {
    if (!enabled) return;
    for (const dir of expandAncestors(selectedPath)) {
      if (dirs[dir] === undefined) load(dir, "replace");
    }
  }, [enabled, selectedPath, dirs, load]);

  const expanded = useMemo(
    () => mergeExpanded(expandAncestors(selectedPath), toggled),
    [selectedPath, toggled],
  );

  const toggle = useCallback(
    (dir: string) => {
      setToggled((prev) => ({ ...prev, [dir]: !expanded[dir] }));
      // First open fetches; closing never does. `undefined` is the only
      // "never asked" state — a loading/failed row keeps what it has.
      if (dirs[dir] === undefined) load(dir, "replace");
    },
    [expanded, dirs, load],
  );

  const retry = useCallback((dir: string) => load(dir, "replace"), [load]);

  const loadMore = useCallback(
    (dir: string, cursor: string) => load(dir, "append", cursor),
    [load],
  );

  const refresh = useCallback(() => {
    const targets = new Set<string>([ROOT_PATH]);
    for (const [dir, on] of Object.entries(expanded)) {
      if (on) targets.add(dir);
    }
    for (const dir of targets) load(dir, "replace");
  }, [expanded, load]);

  return { dirs, expanded, toggle, loadMore, retry, refresh };
}
