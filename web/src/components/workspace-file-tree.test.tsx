import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";

import { WorkspaceFileTree } from "@/components/WorkspaceFileTree";
import type { DirState } from "@/lib/wstree";
import type { WorkspaceFileEntry } from "@/types/generated/api";

/**
 * Markup assertions via `renderToStaticMarkup` (the capabilities.test.tsx
 * precedent: the component's contract is what appears in the markup, and
 * static rendering returns exactly that string, no DOM shim).
 *
 * The fixture is adversarial on the two promises this pane makes: rows are
 * links/download-addresses built from the server's RELATIVE paths only (a
 * host path cannot appear because the client never receives one — and the
 * test proves it renders nothing beyond the typed fields), and the
 * loading/empty/failed triads are distinguishable in the output.
 */

const entry = (
  name: string,
  path: string,
  kind: WorkspaceFileEntry["kind"],
  size: number | null = null,
): WorkspaceFileEntry => ({
  name,
  path,
  kind,
  size,
  mtime: "2026-12-20T10:00:00+00:00",
});

const noop = (): void => undefined;

const base = {
  expanded: {} as Record<string, boolean>,
  selectedPath: null as string | null,
  onToggle: noop,
  onLoadMore: noop,
  onRetry: noop,
};

function render(
  dirs: Record<string, DirState>,
  over: Partial<typeof base> = {},
) {
  return renderToStaticMarkup(
    <WorkspaceFileTree dirs={dirs} {...base} {...over} />,
  );
}

describe("WorkspaceFileTree", () => {
  it("renders the three kinds with their affordances", () => {
    const html = render(
      {
        ".": {
          status: "ready",
          entries: [
            entry("notes", "notes", "dir"),
            entry("link", "link", "symlink"),
            entry("a.txt", "a.txt", "file", 5),
          ],
          nextCursor: null,
          error: null,
        },
      },
      { expanded: { ".": true } },
    );
    // dir: a toggle button, not a link (expansion is local state)
    expect(html).toContain('aria-expanded="false"');
    // file: a ?path= link AND a download anchor
    expect(html).toContain("/workspace?path=a.txt");
    expect(html).toContain("/workspaces/current/file?path=a.txt");
    // symlink: inert — no href points at its path
    expect(html).not.toContain("workspace?path=link");
    expect(html).toContain("↗");
  });

  it("an expanded open dir nests its children", () => {
    const html = render(
      {
        ".": {
          status: "ready",
          entries: [entry("notes", "notes", "dir")],
          nextCursor: null,
          error: null,
        },
        notes: {
          status: "ready",
          entries: [entry("b.md", "notes/b.md", "file", 2)],
          nextCursor: null,
          error: null,
        },
      },
      { expanded: { ".": true, notes: true } },
    );
    expect(html).toContain("b.md");
    expect(html).toContain("/workspace?path=notes%2Fb.md");
  });

  it("failed keeps stale rows and shows the retry strip", () => {
    const html = render({
      ".": {
        status: "failed",
        entries: [entry("old.txt", "old.txt", "file", 1)],
        nextCursor: null,
        error: "cannot reach the service",
      },
    });
    expect(html).toContain("old.txt"); // stale rows survive the failure
    expect(html).toContain("couldn&#x27;t read this folder");
    expect(html).toContain("cannot reach the service");
    expect(html).toContain("retry");
  });

  it("empty vs failed vs loading never print alike", () => {
    const empty = render({
      ".": { status: "ready", entries: [], nextCursor: null, error: null },
    });
    expect(empty).toContain("nothing here yet");
    expect(empty).not.toContain("retry");
    const loading = render({
      ".": { status: "loading", entries: [], nextCursor: null, error: null },
    });
    expect(loading).toContain("loading…");
    expect(loading).toContain('aria-busy="true"');
  });

  it("a held cursor shows load-more", () => {
    const html = render({
      ".": {
        status: "ready",
        entries: [entry("a", "a", "file", 1)],
        nextCursor: "c2",
        error: null,
      },
    });
    expect(html).toContain("load more");
  });

  it("selection highlights the row and no host path can appear", () => {
    const html = render(
      {
        ".": {
          status: "ready",
          entries: [entry("a.txt", "a.txt", "file", 5)],
          nextCursor: null,
          error: null,
        },
      },
      { selectedPath: "a.txt" },
    );
    expect(html).toContain("bg-stone-200"); // the selected row's class
    // The renderer only ever sees typed fields: a fixture without host
    // paths renders none. (The server contract is pinned service-side; this
    // is the client half of "the absence cannot be reconstructed".)
    expect(html).not.toMatch(/\/(home|Users|var|tmp)\//);
  });
});
