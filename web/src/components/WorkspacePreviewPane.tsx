"use client";

/** The preview pane for a selected workspace file (M17/T17.9).

The classification is `classifyPreview`'s (pure, tested in `wstree`); this
component only maps each class to a renderer — and there is deliberately NO
class that injects markup from the file:

- markdown → `<Markdown>` (react-markdown without `rehype-raw`: raw HTML
  inside the file renders as text, the same rule the chat transcript lives
  by);
- code → `CodeBlock` with the file's extension as the language label;
- plain text → `<pre>`;
- image (magic-sniffed server-side) → `<img src={workspaceFileUrl(...)}>` —
  cookie-authed, attachment-disposition bytes render fine in an `<img>`;
- binary / html / svg / too-large → a download card. `.html` and `.svg` are
  web assets and get NO view, not even source: the affordance a file manager
  owes them is "download", and opening them locally is the user's choice
  (the §8.6 no-inline-render guard, completed client-side).

The header row shows only typed fields the server sent (name, size, mtime,
download). Workspace-relative paths stay in the URL, not on the canvas —
same spelling discipline as the tree.
*/

import { CodeBlock, Markdown } from "@/components/Markdown";
import { workspaceFileUrl } from "@/lib/api";
import { formatRelative } from "@/lib/time";
import {
  classifyPreview,
  fileExtension,
  formatSize,
  isWebAsset,
  type PreviewClass,
} from "@/lib/wstree";
import type { WorkspacePreviewView } from "@/lib/useWorkspacePreview";

export interface WorkspacePreviewPaneProps {
  path: string;
  view: WorkspacePreviewView;
}

export function WorkspacePreviewPane({
  path,
  view,
}: WorkspacePreviewPaneProps) {
  const cls: PreviewClass = classifyPreview({
    preview: view.data,
    failureStatus: view.failureStatus,
  });
  const name = path.slice(path.lastIndexOf("/") + 1);

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-stone-200 pb-2">
        <span className="font-mono text-[13px] text-stone-800" title={name}>
          {name}
        </span>
        {view.data ? (
          <span className="text-[11px] text-stone-400">
            {formatSize(view.data.size)}
            {view.data.mtime ? ` · ${formatRelative(view.data.mtime)}` : ""}
          </span>
        ) : null}
        <a
          href={workspaceFileUrl(path)}
          download={name}
          className="ml-auto text-xs text-sky-700 hover:underline"
        >
          download
        </a>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto pt-2">
        {view.status === "loading" ? (
          <p className="text-xs text-stone-400" aria-busy>
            loading…
          </p>
        ) : cls === "markdown" && view.data !== null ? (
          <Markdown text={view.data.text ?? ""} />
        ) : cls === "code" && view.data !== null ? (
          <CodeBlock>
            <code className={`language-${fileExtension(path)}`}>
              {view.data.text ?? ""}
            </code>
          </CodeBlock>
        ) : cls === "text" && view.data !== null ? (
          <pre className="whitespace-pre-wrap font-mono text-[12.5px] leading-relaxed text-stone-800">
            {view.data.text ?? ""}
          </pre>
        ) : cls === "image" ? (
          /* `<img>` not `<Image>`: the bytes are the user's own workspace
             file at an unknown dimension behind a cookie-authed endpoint —
             next/image would want a loader, a size hint, and an optimizer
             round-trip for a preview that must show EXACTLY the stored
             bytes. Same reasoning (and same disable) as MessageRow. */
          // eslint-disable-next-line @next/next/no-img-element
          <img
            src={workspaceFileUrl(path)}
            alt={name}
            className="max-h-[70vh] max-w-full rounded border border-stone-200 object-contain"
          />
        ) : cls === "too-large" ? (
          <Card
            title="Too large to preview"
            body="the preview budget is 512 KiB; this file is bigger."
          />
        ) : cls === "download" ? (
          <Card
            title="No preview for this file"
            body={
              isWebAsset(path)
                ? "it's a web asset — download it to open locally (nothing from the workspace renders as markup here)."
                : "binary content — download it to open locally."
            }
          />
        ) : (
          // "none" or "failed": an honest strip with retry, never a blank.
          <div className="rounded border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
            couldn&apos;t read this file: {view.error ?? "unknown error"}{" "}
            <button type="button" className="underline" onClick={view.retry}>
              retry
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

function Card({ title, body }: { title: string; body: string }) {
  return (
    <div className="inline-block rounded-md border border-stone-200 bg-stone-50 px-4 py-3 text-center">
      <p className="text-[13px] font-medium text-stone-700">{title}</p>
      <p className="mt-1 text-[11px] text-stone-500">{body}</p>
    </div>
  );
}
