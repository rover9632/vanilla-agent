/**
 * Flattening a rendered subtree to its text (T5.5, for the copy button).
 *
 * Lives apart from `Markdown.tsx` because that is where the test seam has to be: the
 * copy button's payload never appears in static markup (it is read at *click* time), so
 * an assertion about "what gets copied" can only be made against this function — the
 * alternative was a jsdom click test for a twelve-line walker.
 *
 * react-markdown hands the `pre` override its own element tree (`<code>` with string or
 * array children — and syntax-highlighting plugins, if one ever lands here, nest spans).
 * Strings and numbers concatenate; elements recurse through `props.children`; anything
 * else contributes nothing. No `toString` on unknown objects: a `[object Object]` in a
 * copied snippet is worse than the missing character.
 */

export function nodeText(node: unknown): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(nodeText).join("");
  if (
    typeof node === "object" &&
    node !== null &&
    "props" in node &&
    (node as { props: { children?: unknown } }).props
  ) {
    return nodeText((node as { props: { children?: unknown } }).props.children);
  }
  return "";
}

/** The code a copy button hands over: the subtree's text, minus one trailing newline
 *  (fenced blocks always carry it; copied code should not). */
export function copyText(children: unknown): string {
  return nodeText(children).replace(/\n$/, "");
}

/**
 * The language a fenced block declared — the header strip's label.
 *
 * react-markdown passes the `pre` override the `<code>` element, and the fence's info
 * string survives only as its `className` (`language-python`). So this walks the same
 * subtree `nodeText` does, looking for that marker rather than trusting a fixed depth:
 * a block with no fence language has no `language-` class anywhere, and the answer is then
 * `null` — "no label" is a real case, not an error.
 *
 * The value is the model's own word, lowercased and nothing more. It is a *hint* about what
 * was written, not a claim that the snippet is that language, so "bash" vs "shell" vs "sh"
 * is none of this code's business: it prints what the fence said.
 */
export function blockLanguage(children: unknown): string | null {
  if (typeof children !== "object" || children === null) return null;
  const props = (children as { props?: Record<string, unknown> }).props;
  const className = props?.["className"];
  if (typeof className === "string") {
    const match = /(?:^|\s)language-(\S+)/.exec(className);
    if (match !== null && match[1] !== "") return match[1].toLowerCase();
  }
  const kids = Array.isArray(children) ? children : (props?.["children"] ?? []);
  for (const child of Array.isArray(kids) ? kids : [kids]) {
    const found = blockLanguage(child);
    if (found !== null) return found;
  }
  return null;
}

/**
 * Copy text to the clipboard, returning whether it worked.
 *
 * Two paths, and the second is why this exists rather than being a one-liner:
 * `navigator.clipboard` **does not exist outside a secure context**, and a self-hosted box
 * opened over a LAN address on plain HTTP is exactly that (the same fact that forced
 * `newClientMsgId`'s fallback in `lib/api.ts`). A copy button that only works on
 * `127.0.0.1` is a button that looks broken in the deployment this product actually ships
 * to, so the legacy `textarea` + `execCommand` path stays as the fallback. It is deprecated,
 * but it is not removed and it is the only option that works there.
 *
 * Both paths are tried in order rather than chosen by feature sniffing alone: an async
 * clipboard can also *reject* (a permission prompt dismissed, a focus loss between click and
 * write), and a rejection should fall through the same way an absent API does.
 */
export async function writeClipboard(text: string): Promise<boolean> {
  const clipboard =
    typeof navigator === "undefined" ? undefined : navigator.clipboard;
  if (clipboard && typeof clipboard.writeText === "function") {
    try {
      await clipboard.writeText(text);
      return true;
    } catch {
      // Falls through to the legacy path.
    }
  }
  if (typeof document === "undefined") return false;
  let area: HTMLTextAreaElement | null = null;
  // Remembered so the click can give focus back: the copy needs a focused, selected
  // element, and without this a keyboard user's place in the page is destroyed by every
  // copy — and this is the path an insecure origin always takes, so that would be the norm.
  const previous = document.activeElement as HTMLElement | null;
  try {
    area = document.createElement("textarea");
    area.value = text;
    // Off-screen rather than `display: none`: a non-rendered element has nothing to select,
    // and `execCommand` copies the *selection*. `fixed` keeps the page from scrolling, and
    // the brief focus move is what makes the copy work in the browsers that require it.
    area.style.position = "fixed";
    area.style.top = "0";
    area.style.left = "0";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.focus();
    area.select();
    return document.execCommand("copy");
  } catch {
    // No `execCommand` (a runtime that dropped it), or no body to append to.
    return false;
  } finally {
    // Removed on every path: a helper element left in the DOM is a node the user can tab
    // into, and a throw between append and remove would leave one behind per click.
    if (area !== null) area.remove();
    if (previous && typeof previous.focus === "function") previous.focus();
  }
}
