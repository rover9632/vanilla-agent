"use client";

/** The workspace file tree pane (M17/T17.8).

Presentational recursion over the hook's directory states: it renders the
`WorkspaceFileEntry` fields the server sent (name/kind/size/mtime) and
nothing else — `path` exists only as the `?path=` link target and the
download URL, never as displayed text (the page shows the name row, the
workspace-relative spelling stays in the URL where the server put it).

Row shapes carry the kind: a directory toggles expansion (local state, not
navigation — the URL answers "which file is selected", not "which folders
are open"); a file is a `<Link>` (the navigation-is-`<Link>` doctrine, so
prefetch and middle-click work); a symlink or `other` entry is inert text —
navigating to a link's bytes from the tree would ask `/file` to resolve a
path the user never saw spelled out.

The per-directory loading/empty/failed triad is the Sidebar's house style:
a failed folder shows its stale rows AND a red retry strip, because "this
refresh failed" and "this folder is empty" must never render the same way.
*/

import Link from "next/link";

import { workspaceFileUrl } from "@/lib/api";
import { formatRelative } from "@/lib/time";
import { formatSize, ROOT_PATH, type DirState } from "@/lib/wstree";
import type { WorkspaceFileEntry } from "@/types/generated/api";

export interface WorkspaceFileTreeProps {
  dirs: Record<string, DirState>;
  expanded: Record<string, boolean>;
  selectedPath: string | null;
  onToggle: (dir: string) => void;
  onLoadMore: (dir: string, cursor: string) => void;
  onRetry: (dir: string) => void;
}

export function WorkspaceFileTree(props: WorkspaceFileTreeProps) {
  return <DirRows {...props} dir={ROOT_PATH} depth={0} />;
}

function DirRows(
  props: WorkspaceFileTreeProps & { dir: string; depth: number },
) {
  const state = props.dirs[props.dir];
  if (
    state === undefined ||
    (state.status === "loading" && state.entries.length === 0)
  ) {
    return (
      <p className="py-1 pl-2 text-xs text-stone-400" aria-busy>
        loading…
      </p>
    );
  }
  return (
    <ul className="space-y-px">
      {state.entries.map((entry) => (
        <EntryRow
          key={entry.path}
          {...props}
          entry={entry}
          depth={props.depth}
        />
      ))}
      {state.entries.length === 0 && state.status === "ready" ? (
        <li className="py-1 pl-2 text-xs text-stone-400">
          {props.dir === ROOT_PATH
            ? "nothing here yet — files the agent works on land here"
            : "empty"}
        </li>
      ) : null}
      {state.status === "failed" ? (
        <li className="my-1 rounded border border-red-200 bg-red-50 px-2 py-1 text-[11px] text-red-700">
          couldn&apos;t read this folder: {state.error}{" "}
          <button
            type="button"
            className="underline"
            onClick={() => props.onRetry(props.dir)}
          >
            retry
          </button>
        </li>
      ) : null}
      {state.nextCursor !== null && state.status !== "loading" ? (
        <li>
          <button
            type="button"
            className="py-1 pl-2 text-[11px] text-sky-700 hover:underline"
            onClick={() =>
              props.onLoadMore(props.dir, state.nextCursor as string)
            }
          >
            load more…
          </button>
        </li>
      ) : null}
    </ul>
  );
}

function EntryRow(
  all: WorkspaceFileTreeProps & { entry: WorkspaceFileEntry; depth: number },
) {
  const { entry, depth, ...props } = all;
  const indent = { paddingLeft: `${depth * 14 + 4}px` };
  const selected = props.selectedPath === entry.path;
  const meta = (
    <span className="ml-auto flex shrink-0 gap-2 pl-2 text-[11px] text-stone-400">
      {entry.kind === "file" ? <span>{formatSize(entry.size)}</span> : null}
      {entry.mtime ? <span>{formatRelative(entry.mtime)}</span> : null}
    </span>
  );

  if (entry.kind === "dir") {
    const open = props.expanded[entry.path] === true;
    return (
      <li>
        <button
          type="button"
          style={indent}
          aria-expanded={open}
          onClick={() => props.onToggle(entry.path)}
          className="flex w-full items-center gap-1.5 rounded py-1 pr-2 text-left text-[13px] text-stone-700 hover:bg-stone-100"
        >
          <span aria-hidden className="w-3 text-center text-stone-400">
            {open ? "▾" : "▸"}
          </span>
          <span className="truncate" title={entry.name}>
            {entry.name}
          </span>
          {meta}
        </button>
        {open ? (
          <DirRows {...props} dir={entry.path} depth={depth + 1} />
        ) : null}
      </li>
    );
  }

  if (entry.kind !== "file") {
    // symlink / other: inert. The target is deliberately not shown (the
    // server never sends it, §8.6), and no byte-fetch is offered from the
    // tree row — a link's resolved location is not what this row names.
    return (
      <li
        style={indent}
        className="flex w-full items-center gap-1.5 py-1 pr-2 text-[13px] text-stone-400"
      >
        <span aria-hidden className="w-3 text-center">
          {entry.kind === "symlink" ? "↗" : "·"}
        </span>
        <span className="truncate italic" title={entry.name}>
          {entry.name}
        </span>
        {meta}
      </li>
    );
  }

  return (
    <li style={indent} className="flex items-center gap-1.5 pr-2">
      <Link
        href={`/workspace?path=${encodeURIComponent(entry.path)}`}
        className={`flex min-w-0 flex-1 items-center gap-1.5 rounded py-1 text-[13px] hover:bg-stone-100 ${
          selected ? "bg-stone-200 text-stone-900" : "text-stone-700"
        }`}
      >
        <span aria-hidden className="w-3" />
        <span className="truncate" title={entry.name}>
          {entry.name}
        </span>
        {meta}
      </Link>
      <a
        href={workspaceFileUrl(entry.path)}
        download={entry.name}
        title="download"
        className="shrink-0 text-[11px] text-stone-400 hover:text-sky-700"
      >
        ⬇
      </a>
    </li>
  );
}
