"use client";

/**
 * Markdown + code-block rendering for answers (T5.5's 渲染).
 *
 * `react-markdown` is the renderer, and the reason it is safe to point at model output
 * is what it does *not* do: raw HTML in the source is not rehyped into elements (that
 * needs `rehype-raw`, deliberately not a dependency), so there is no `dangerouslySetInnerHTML`
 * path for a prompt-injected answer to ride, and `urlTransform`'s default already drops
 * `javascript:`-style hrefs. `remark-gfm` is added because models emit tables and task
 * lists constantly — an unrendered `| --- |` wall is worse than plain pre-wrap.
 *
 * Deliberately absent, in one line each:
 * - **syntax highlighting** (user-selected for T5.5): a grammar-per-language bundle is
 *   the heaviest thing this frontend could carry, and the copy button + monospace block
 *   do the actual work; revisit if real answers need it.
 * - **user-message markdown**: `MessageRow` renders user text pre-wrap. The model is the
 *   markdown author here; echoing the user's own text back through a parser can turn
 *   their paste into a heading they never wrote.
 * - **`katex`/mermaid/etc.**: render-time code execution from text is a threat-model
 *   decision, not a feature flag.
 *
 * Streaming note: the whole partial text is re-parsed per delta. At this document size
 * that is sub-millisecond and it keeps the stateless property that made the reducer's
 * "fold from zero is fine" rule true on the rendering layer too — no incremental parser
 * to get out of sync with a replay.
 */

import { useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { copyText } from "@/lib/codetext";

/** One fenced block: header strip with the copy affordance, scrolling body.
 *  No language chip — the info is in the class already and rendering it invites
 *  "bash" vs "shell" naming fights the model cannot win. */
export function CodeBlock({ children }: { children?: React.ReactNode }) {
  const code = copyText(children);
  const [copied, setCopied] = useState<"idle" | "copied" | "unavailable">(
    "idle",
  );

  const copy = () => {
    // `navigator.clipboard` is missing outright on insecure origins (plain-http LAN
    // access to a self-hosted box is one), and its write can reject. Either way the
    // button says so rather than silently doing nothing — the copy is the affordance
    // this component exists for.
    if (typeof navigator === "undefined" || !navigator.clipboard) {
      setCopied("unavailable");
      return;
    }
    navigator.clipboard.writeText(code).then(
      () => setCopied("copied"),
      () => setCopied("unavailable"),
    );
  };

  return (
    <div className="group my-2 overflow-hidden rounded-md border border-stone-200 bg-stone-900">
      <div className="flex items-center justify-end border-b border-stone-700/60 px-2 py-1">
        <button
          type="button"
          onClick={copy}
          className="rounded px-2 py-0.5 text-[11px] text-stone-300 hover:bg-stone-700 hover:text-white"
        >
          {copied === "idle"
            ? "copy"
            : copied === "copied"
              ? "copied"
              : "copy unavailable"}
        </button>
      </div>
      <pre className="overflow-x-auto px-3 py-2 text-[12.5px] leading-relaxed text-stone-100">
        {children}
      </pre>
    </div>
  );
}

export function Markdown({ text }: { text: string }) {
  return (
    <div className="md text-sm leading-relaxed">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          // Explicit props only, never a `...rest` spread: react-markdown hands every
          // component the hast `node` (ExtraProps), and spreading it onto a DOM element
          // is a React warning plus a serialized AST in the markup. An element that
          // names what it renders cannot leak that way.
          pre: ({ children }) => <CodeBlock>{children}</CodeBlock>,
          a: ({ children, href, title }) => (
            <a
              href={href}
              title={title}
              target="_blank"
              rel="noopener noreferrer nofollow"
            >
              {children}
            </a>
          ),
          img: ({ alt, src }) => (
            // Remote images are the one thing markdown output can point at this
            // browser for, so they load only same-service/https URLs the browser
            // would fetch anyway — no custom handling beyond sizing. (M6 artifacts
            // will give this an `img` route of its own.) next/image needs known
            // dimensions or allowlisted hosts; model-authored images are neither
            // until that route exists.
            // eslint-disable-next-line @next/next/no-img-element
            <img
              src={src}
              alt={alt ?? ""}
              className="my-2 max-h-64 rounded-md border border-stone-200"
              loading="lazy"
            />
          ),
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
