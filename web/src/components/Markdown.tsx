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
 *   do the actual work; revisit if real answers need it. The header strip *names* the
 *   language (`lib/codetext.ts:blockLanguage`) without colouring a single token.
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

import { blockLanguage, copyText, writeClipboard } from "@/lib/codetext";

/**
 * One fenced block: a header strip naming the fence's language, a copy button, and the
 * scrolling body — light on purpose (`bg-stone-100`, header one shade deeper) so a snippet
 * inside a mostly-light transcript reads as a quotation of code rather than as a hole in the
 * page, and so it sits one step below the inline-`code` chips `globals.css` styles.
 *
 * The language label is **the fence's own word, lowercased and nothing else** ("bash" stays
 * "bash", "sh" stays "sh"). It is a hint about what was written, not a claim that the snippet
 * parses as that language, so there is no alias table to maintain and no normalization for a
 * model to disagree with. A fence with no info string reads as `code`.
 */
export function CodeBlock({ children }: { children?: React.ReactNode }) {
  const code = copyText(children);
  const language = blockLanguage(children);
  const [copied, setCopied] = useState<"idle" | "copied" | "unavailable">(
    "idle",
  );

  const copy = () => {
    // Two paths live behind `writeClipboard`: the async Clipboard API and, on insecure
    // origins where that API does not exist at all (plain-http LAN access to a self-hosted
    // box), the legacy selection + `execCommand` fallback. Either way the button says what
    // happened rather than silently doing nothing — copying is the reason it exists.
    writeClipboard(code).then(
      (ok) => setCopied(ok ? "copied" : "unavailable"),
      () => setCopied("unavailable"),
    );
  };

  return (
    <div className="my-2 overflow-hidden rounded-md border border-stone-200 bg-stone-100">
      <div className="flex items-center justify-between gap-2 border-b border-stone-200 bg-stone-200 px-2 py-1">
        <span className="min-w-0 truncate font-mono text-[11px] tracking-wide text-stone-600">
          {language ?? "code"}
        </span>
        <button
          type="button"
          onClick={copy}
          className="shrink-0 rounded px-2 py-0.5 text-[11px] text-stone-600 hover:bg-stone-300/60 hover:text-stone-900"
        >
          {copied === "idle"
            ? "copy"
            : copied === "copied"
              ? "copied"
              : "copy unavailable"}
        </button>
      </div>
      <pre className="overflow-x-auto px-3 py-2 text-[12.5px] leading-relaxed text-stone-800">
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
