/** Pure logic behind the workspace browse page (M17/T17.7+).

The page's components stay thin; the interesting decisions — how directory
pages fold into a lazily-expanded tree, how a `?path=` deep link seeds which
directories must be open, how a preview triage maps to a render class, the
reset confirmation state machine — are here, so they are vitest-covered on
platform primitives (no DOM, no fetch), the same doctrine as `transcript.ts`
and `reduce.ts`.

Nothing here invents a server fact: the tree holds only what
`WorkspaceFilePage.entries` carried, the preview class is derived from the
typed `WorkspacePreview` fields (or the 413 `ApiFailure`), and the reset copy
quotes the server's `kept` list. A field the service omitted cannot appear
through this layer either.
*/

import type {
  WorkspaceFileEntry,
  WorkspaceFilePage,
  WorkspacePreview,
  WorkspaceStateView,
} from "@/types/generated/api";

/** The header chip's color family for each sandbox posture: a running
 *  container is the healthy case (sky), absent/stopped is neutral (stone,
 *  "nothing live but that is fine"), and disabled/unknown is the one a user
 *  should notice (amber) — both mean "the container view is degraded here",
 *  not "your files are gone". The component maps these to Tailwind classes;
 *  the mapping itself is here so it is a testable decision, not a
 *  `className` string buried in JSX. */
export type StatusTone = "sky" | "stone" | "amber";

export function sandboxTone(state: WorkspaceStateView["sandbox"]): StatusTone {
  switch (state) {
    case "running":
      return "sky";
    case "absent":
    case "stopped":
      return "stone";
    case "disabled":
    case "unknown":
      return "amber";
  }
}

/** One directory's loaded state in the page's tree. `status` is per-directory
 *  so a slow folder cannot leave the whole tree spinning, and `error` sits
 *  beside retained `entries` — a failed refresh keeps showing what we had
 *  rather than blanking to a lie. */
export type DirStatus = "loading" | "ready" | "failed";

export interface DirState {
  status: DirStatus;
  entries: WorkspaceFileEntry[];
  nextCursor: string | null;
  error: string | null;
}

export const ROOT_PATH = ".";

/** The path of `name` inside `parent`. The root is spelled `.` server-side and
 *  its children have no leading `./` (the server echoes `name` as their path),
 *  so this mirrors that exact contract — the tree keys and the preview/file
 *  URLs must be the same strings the server produced. */
export function childPath(parent: string, name: string): string {
  return parent === ROOT_PATH ? name : `${parent}/${name}`;
}

/** Every ancestor directory of a workspace path, outermost first, root
 *  included. Seeds the expanded set so a deep link (`?path=notes/a/plan.md`)
 *  opens the folders the file lives in. A path with no directory yields just
 *  the root. */
export function expandAncestors(path: string | null): string[] {
  if (path === null || path === "" || path === ROOT_PATH) return [ROOT_PATH];
  const segments = path.split("/");
  const dirs: string[] = [];
  // depth runs 1..length-1, so `slice(0, depth)` never includes the last
  // segment (the file name) — every produced path is a real ancestor dir.
  for (let depth = 1; depth < segments.length; depth += 1) {
    dirs.push(segments.slice(0, depth).join("/"));
  }
  return [ROOT_PATH, ...dirs];
}

/** Which directories are open: the deep link's ancestors by default, each
 *  one overridden by an explicit user toggle (open OR close — closing a
 *  link-seeded ancestor must stick until the user says otherwise). The root
 *  is always open: its rows ARE the tree. Derived, never synced: the URL is
 *  an input here, not state to mirror. */
export function mergeExpanded(
  ancestorPaths: string[],
  toggled: Record<string, boolean>,
): Record<string, boolean> {
  const out: Record<string, boolean> = {};
  for (const dir of ancestorPaths) out[dir] = true;
  for (const [dir, open] of Object.entries(toggled)) out[dir] = open;
  out[ROOT_PATH] = true;
  return out;
}

/** Fold one fetched page into the directory map. `append` (Load more) keeps
 *  the entries already shown and takes the new cursor; a plain (re)load
 *  replaces them. Only `entries` concatenate — a directory is keyed by path,
 *  so there is no cross-page merge to get wrong. */
export function foldPage(
  prev: Record<string, DirState>,
  dirPath: string,
  page: WorkspaceFilePage,
  mode: "replace" | "append",
): Record<string, DirState> {
  const before = prev[dirPath];
  const entries =
    mode === "append" && before
      ? [...before.entries, ...page.entries]
      : page.entries;
  return {
    ...prev,
    [dirPath]: {
      status: "ready",
      entries,
      nextCursor: page.next_cursor,
      error: null,
    },
  };
}

/** Mark a directory as in-flight without dropping what it already holds (so a
 *  refresh keeps the old rows visible under a spinner, never a blank). */
export function markLoading(
  prev: Record<string, DirState>,
  dirPath: string,
): Record<string, DirState> {
  const before = prev[dirPath];
  return {
    ...prev,
    [dirPath]: before
      ? { ...before, status: "loading", error: null }
      : { status: "loading", entries: [], nextCursor: null, error: null },
  };
}

/** Record a failed fetch for a directory. Retains any entries from a prior
 *  success — the failed strip says "this refresh errored" next to still-shown
 *  content, the house loading/empty/failed posture. */
export function markFailed(
  prev: Record<string, DirState>,
  dirPath: string,
  error: string,
): Record<string, DirState> {
  const before = prev[dirPath];
  return {
    ...prev,
    [dirPath]: {
      status: "failed",
      entries: before?.entries ?? [],
      nextCursor: before?.nextCursor ?? null,
      error,
    },
  };
}

/** How the preview pane should render a selected file. Derived purely from
 *  the typed triage plus the one client-side fact the pane needs: a 413 is a
 *  size refusal with no preview body, so it shows the download card too. */
export type PreviewClass =
  "markdown" | "code" | "text" | "image" | "download" | "too-large" | "none";

/** Extensions the `CodeBlock` should syntax-highlight. Deliberately a modest
 *  allow-list: an unknown suffix falls through to plain `text` (still fully
 *  readable), which is the honest default — a wrong language guess would
 *  mis-highlight the user's own file. */
const CODE_EXTENSIONS: ReadonlySet<string> = new Set([
  "py",
  "sh",
  "bash",
  "zsh",
  "js",
  "mjs",
  "cjs",
  "ts",
  "tsx",
  "jsx",
  "json",
  "jsonc",
  "yaml",
  "yml",
  "toml",
  "ini",
  "cfg",
  "go",
  "rs",
  "c",
  "h",
  "cpp",
  "java",
  "sql",
  "css",
  "makefile",
  "dockerfile",
]);

/** The lowercase final extension of a path (no dot); `""` when there is none.
 *  Uses the last `.` in the basename only, so `archive.tar.gz` → `gz` and
 *  `notes` → `""`. */
export function fileExtension(path: string): string {
  const base = path.slice(path.lastIndexOf("/") + 1);
  const dot = base.lastIndexOf(".");
  return dot <= 0 ? "" : base.slice(dot + 1).toLowerCase();
}

export interface PreviewInput {
  /** The triage response, or `null` when the fetch failed before answering. */
  preview: WorkspacePreview | null;
  /** The preview fetch's HTTP status, if it failed (413 is the size cap). */
  failureStatus: number | null;
}

/** Text kinds we refuse to render even as a source block: they ARE web
 *  assets, and a file manager that offers them as **download** is the honest
 *  affordance (open locally is the user's call). Kept separate from
 *  `CODE_EXTENSIONS` so the intent — "never a live/inline path for these" —
 *  is a named set, not an absence. */
const DOWNLOAD_ONLY_EXTENSIONS: ReadonlySet<string> = new Set([
  "html",
  "htm",
  "svg",
]);

/** The web-asset half of the download-only set (pane copy reads this rather
 *  than re-listing extensions — one author for the classification). */
export function isWebAsset(path: string): boolean {
  return DOWNLOAD_ONLY_EXTENSIONS.has(fileExtension(path));
}

export function classifyPreview({
  preview,
  failureStatus,
}: PreviewInput): PreviewClass {
  if (failureStatus === 413) return "too-large";
  if (preview === null) return "none";
  if (preview.kind === "image") return "image";
  if (preview.kind === "binary") return "download";
  // kind === "text": route by the extension. Web assets (html/svg) go to the
  // download card — no path turns workspace bytes into live markup here, and
  // even a source view of an html file is rarely what the user wants (the XSS
  // guard, §8.6, plus honest affordance).
  const ext = fileExtension(preview.path);
  if (DOWNLOAD_ONLY_EXTENSIONS.has(ext)) return "download";
  if (ext === "md" || ext === "markdown") return "markdown";
  if (CODE_EXTENSIONS.has(ext)) return "code";
  return "text";
}

/** Byte size for a file-manager row: binary-ish KB/MB is what people scan.
 *  Null (a directory or un-stat-able entry) renders as an em dash, not `0 B`
 *  — "no size" and "empty file" are different facts. */
export function formatSize(bytes: number | null): string {
  if (bytes === null) return "—";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = -1;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const shown = value >= 10 ? Math.round(value).toString() : value.toFixed(1);
  return `${shown} ${units[unit]}`;
}

/** The reset confirmation flow as an explicit machine. `sending` cannot be
 *  cancelled (a second click during the POST is a double-wipe, so it is
 *  refused by construction); success/failure are terminal until the dialog
 *  closes back to `idle`. */
export type ResetPhase = "idle" | "confirming" | "sending" | "done" | "failed";

export type ResetEvent = "ask" | "cancel" | "confirm" | "ok" | "fail" | "close";

export function nextResetPhase(
  phase: ResetPhase,
  event: ResetEvent,
): ResetPhase {
  switch (phase) {
    case "idle":
      return event === "ask" ? "confirming" : phase;
    case "confirming":
      if (event === "cancel" || event === "close") return "idle";
      if (event === "confirm") return "sending";
      return phase;
    case "sending":
      if (event === "ok") return "done";
      if (event === "fail") return "failed";
      return phase; // cancel/close ignored: the POST is in flight
    case "done":
      return event === "close" ? "idle" : phase;
    case "failed":
      if (event === "close") return "idle";
      // "try again" straight from the failure card: the confirmation was
      // already given once, re-asking would be theater.
      return event === "ask" ? "confirming" : phase;
  }
}

/** Whether an event should fire the actual POST (guards the double-send: only
 *  the confirming→sending edge calls the API). */
export function shouldSendReset(event: ResetEvent): boolean {
  return event === "confirm";
}
