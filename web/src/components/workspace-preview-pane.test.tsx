import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";

import { WorkspacePreviewPane } from "@/components/WorkspacePreviewPane";
import type { WorkspacePreviewView } from "@/lib/useWorkspacePreview";
import type { WorkspacePreview } from "@/types/generated/api";

/**
 * Static-markup assertions (the tree/capabilities test precedent). The
 * contract under test is the DISPATCH: each `classifyPreview` class reaches
 * exactly one renderer, and the security promise rides on two of the edges —
 * markdown files never execute raw HTML (no rehype-raw, proven here with an
 * adversarial body) and html/svg files never reach any renderer at all, not
 * even a source block.
 */

const preview = (
  path: string,
  kind: WorkspacePreview["kind"],
  text: string | null,
): WorkspacePreview => ({
  path,
  kind,
  media_type: "text/plain",
  size: text === null ? 0 : text.length,
  mtime: "2026-12-20T10:00:00+00:00",
  text,
});

function view(
  data: WorkspacePreview | null,
  over: Partial<WorkspacePreviewView> = {},
): WorkspacePreviewView {
  return {
    data,
    failureStatus: null,
    error: null,
    status: data ? "ready" : "loading",
    retry: () => undefined,
    ...over,
  };
}

function render(path: string, v: WorkspacePreviewView): string {
  return renderToStaticMarkup(<WorkspacePreviewPane path={path} view={v} />);
}

describe("WorkspacePreviewPane", () => {
  it("header shows name, size and the download URL", () => {
    const html = render(
      "notes/todo.md",
      view(preview("notes/todo.md", "text", "- [x] done")),
    );
    expect(html).toContain("todo.md"); // basename only, no workspace path
    expect(html).toContain(
      'href="/api/v1/workspaces/current/file?path=notes%2Ftodo.md"',
    );
    expect(html).toContain("10 B"); // "- [x] done".length
  });

  it("markdown renders through the transcript renderer, raw HTML stays text", () => {
    const html = render(
      "a.md",
      view(
        preview(
          "a.md",
          "text",
          "# Title\n<img src=x onerror=alert(1)>\n<script>evil()</script>",
        ),
      ),
    );
    expect(html).toContain("<h1"); // parsed markdown
    expect(html).toContain("Title");
    // No live tag from the file's own markup (react-markdown w/o rehype-raw):
    expect(html).not.toContain('<img src="x"');
    expect(html).not.toContain("<script>");
  });

  it("code files get the labeled CodeBlock", () => {
    const html = render("s.py", view(preview("s.py", "text", "print(1)")));
    expect(html).toContain("py"); // language label
    expect(html).toContain("copy");
    expect(html).toContain("print(1)");
  });

  it("an empty text file is an empty view, not a failure strip", () => {
    const html = render("e", view(preview("e", "text", "")));
    expect(html).not.toContain("couldn&#x27;t read this file");
    expect(html).not.toContain("No preview");
  });

  it("image kind points an <img> at the raw route", () => {
    const html = render("p.png", view(preview("p.png", "image", null)));
    expect(html).toContain('src="/api/v1/workspaces/current/file?path=p.png"');
    expect(html).toContain("<img");
  });

  it("413 maps to the too-large card, never body text", () => {
    const html = render(
      "big.md",
      view(null, {
        status: "failed",
        failureStatus: 413,
        error: "file too large to preview",
      }),
    );
    expect(html).toContain("Too large to preview");
    expect(html).toContain("download");
  });

  it("binary gets the plain card; html/svg get the web-asset card", () => {
    expect(render("d.bin", view(preview("d.bin", "binary", null)))).toContain(
      "binary content",
    );
    expect(
      render("page.html", view(preview("page.html", "text", "<b>x</b>"))),
    ).toContain("web asset");
    expect(render("i.svg", view(preview("i.svg", "text", "<svg/>")))).toContain(
      "web asset",
    );
  });

  it("a failed read is an honest strip with retry", () => {
    const html = render(
      "x.txt",
      view(null, {
        status: "failed",
        failureStatus: 500,
        error: "internal error",
      }),
    );
    expect(html).toContain("couldn&#x27;t read this file");
    expect(html).toContain("internal error");
    expect(html).toContain("retry");
  });

  it("loading paints busy, not blank", () => {
    const html = render("x.txt", view(null, { status: "loading" }));
    expect(html).toContain("loading…");
    expect(html).toContain('aria-busy="true"');
  });
});
